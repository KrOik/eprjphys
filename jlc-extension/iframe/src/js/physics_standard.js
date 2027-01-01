  const PhysicsPanel = (() => {
    // Unified progressive-disclosure Physics workspace. Controls and drawers stay
    // in their static DOM homes; no runtime node reparenting occurs.
    const key = 'eprjphys.physicsPanel';
    try {
      const legacy = localStorage.getItem(key);
      if (legacy != null && legacy !== 'standard') localStorage.removeItem(key);
    } catch (_) {}
    const standard = () => true;
    const active = () => Router.current() === 'physics';
    const app = () => $('edsApp');
    const esc = escapeHtml;
    const button = (t, attrs, cls='') => `<button type="button" class="btn btn-xs ${cls}" ${attrs}>${esc(t)}</button>`;
    const badge = (text, type='warn') => `<span class="badge ${type}">${esc(text)}</span>`;
    const row = content => `<div class="overview-head-row">${content}</div>`;
    const spacer = '<span class="spacer"></span>';
    const menuItems = {
      signalReturn: [
        ['信号完整性与回流',['地平面跨分割','splits'],['阻抗与差分','impedance'],['阻抗与阶跃','zprofile'],['开关电源噪声耦合','crosstalk']],
        ['回流参数与工作台',['回流求解参数','returnPathParams'],['地回流工作台','btnRailGndReturn']],
      ],
      studies: [
        ['电源与载流',['全板电源','rails'],['压降与载流','hotspots'],['过孔载流','vias']],
        ['改板',['四步缝合与扇出','btnStitchToggle']],
      ],
      more: [
        ['工程',['打开文件…','btnLocalFile'],['导出引脚表','btnExportPinout']],
        ['面板',['快速引导','btnPhysicsGuide'],['快捷键速查','btnOpenShortcuts'],['设置','btnOpenSettings']],
      ],
      display: [
        ['热力场',['热力场叠加','chkShowHeatmapOverlay'],['等值线','chkFieldContours'],['电流矢量','chkCurrentVectors'],['精算区标注','chkRefinementOverlay']],
        ['画布高亮',['当前网络铜线','chkHlCopper'],['过孔','chkHlVias'],['元件','chkHlComponents']],
        ['问题与改板',['热点及修改点','chkHlModified'],['总览叠加回流问题','splitsOverlay'],['总览叠加改板建议','patchOverlay']],
      ],
    };
    let menuButton, side, manualCollapse, lastBoard, lastNet;
    let expanded = false, selected = null, preview = null, showBlocked = false;
    let splitsOverlay = false, patchOverlay = false;
    const showSplits = () => !active() || splitsOverlay || state.activeRightTab === 'splits' ||
      Boolean(state.activeTarget && state.activeTarget.kind === 'split');
    const showPatches = () => !active() || patchOverlay || state.activeRightTab === 'patches' ||
      Boolean(state.activeTarget && state.activeTarget.kind === 'patch');
    function closeMenu(opts) {
      const el = $('stdMenu');
      if (el && typeof EDS !== 'undefined' && EDS?.MenuButton) {
        EDS.MenuButton.close(el, opts);
        menuButton = null;
        return;
      }
      if (!menuButton) return;
      menuButton.setAttribute('aria-expanded', 'false');
      menuButton = null;
      if (el) {
        el.hidden = true;
        el.classList.remove('open');
      }
    }
    function populateMenu(btn, el) {
      if (!btn || !el) return;
      const name = btn.dataset.stdMenu;
      if (!name || !menuItems[name]) return;
      menuButton = btn;
      const label = (btn.getAttribute('aria-label') || btn.textContent || '').replace(/[▾▴]/g, '').trim() || '物理分析菜单';
      el.setAttribute('aria-label', label);
      el.innerHTML = menuItems[name].map(([group, ...items], gi) =>
        `<div class="so-menu-group" role="group" aria-labelledby="stdMenuGrp${gi}">` +
        `<div class="so-menu-heading" id="stdMenuGrp${gi}">${esc(group)}</div>` +
        items.map(([title, id]) => {
          if (name === 'display') {
            const inputEl = /** @type {HTMLInputElement|null} */ ($(id));
            const disabled = Boolean(inputEl && inputEl.disabled);
            const on = !disabled && (id === 'splitsOverlay' ? splitsOverlay : id === 'patchOverlay' ? patchOverlay : Boolean(inputEl?.checked));
            const tip = inputEl?.closest?.('label')?.getAttribute('title') || inputEl?.title || '';
            const tipAttr = tip ? ` title="${esc(tip)}"` : '';
            return `<button type="button" class="btn btn-xs so-menu-item" role="menuitemcheckbox" aria-checked="${on ? 'true' : 'false'}" data-filter="${id}" tabindex="-1"${disabled ? ' disabled' : ''}${tipAttr}><span class="so-menu-check" aria-hidden="true">${on ? '✓' : ''}</span><span>${esc(title)}</span></button>`;
          }
          const integrityAttr = (id === 'zprofile' || id === 'crosstalk') ? ` data-integrity-open="${id}"` : '';
          return button(title, `role="menuitem" tabindex="-1" data-choice="${id}"${integrityAttr} ${/** @type {HTMLButtonElement|null} */ ($(id))?.disabled ? 'disabled' : ''}`, 'so-menu-item');
        }).join('') +
        '</div>'
      ).join('<div class="so-menu-sep" role="separator"></div>');
      if (name === 'signalReturn' || name === 'studies') {
        const signal = document.querySelector('[data-rtab="impedance"] svg');
        const impBtn = el.querySelector('[data-choice="impedance"]');
        if (signal && impBtn) impBtn.prepend(signal.cloneNode(true));
      }
      const rect = btn.getBoundingClientRect();
      const zoom = el.getBoundingClientRect().width / el.offsetWidth;
      el.style.left = Math.max(0, rect.right / zoom - el.offsetWidth) + 'px';
      el.style.top = Math.max(0, Math.min((rect.bottom + 3) / zoom, innerHeight / zoom - el.offsetHeight)) + 'px';
    }
    function toggleDisplayFilter(btn) {
      if (!btn || btn.disabled) return;
      const id = btn.dataset.filter;
      if (!id) return;
      let next = btn.getAttribute('aria-checked') !== 'true';
      if (id === 'splitsOverlay') {
        splitsOverlay = next;
      } else if (id === 'patchOverlay') {
        patchOverlay = next;
        const patchChk = /** @type {HTMLInputElement|null} */ ($('chkShowPatchOverlay'));
        if (patchOverlay && patchChk && !patchChk.checked) patchChk.click();
      } else {
        const input = /** @type {HTMLInputElement|null} */ ($(id));
        if (input) {
          if (input.disabled) return;
          input.click();
          next = Boolean(input.checked);
        }
      }
      btn.setAttribute('aria-checked', next ? 'true' : 'false');
      const chk = btn.querySelector('.so-menu-check');
      if (chk) chk.textContent = next ? '✓' : '';
      scheduleHeatmapRender();
    }
    function menu(btn) {
      const el = $('stdMenu');
      if (el && typeof EDS !== 'undefined' && EDS?.MenuButton) {
        if (EDS.MenuButton.isOpen(el) && EDS.MenuButton.getActiveTrigger(el) === btn) {
          EDS.MenuButton.close(el, { restoreFocus: false });
        } else {
          EDS.MenuButton.open(el, btn, { focus: 'first' });
        }
        return;
      }
      const old = menuButton;
      closeMenu();
      if (old === btn) return;
      if (!el) return;
      btn.setAttribute('aria-expanded', 'true');
      el.hidden = false;
      el.classList.add('open');
      populateMenu(btn, el);
      /** @type {HTMLElement} */ (el.querySelector('button:not(:disabled),input'))?.focus({ preventScroll: true });
    }
    function choose(id) {
      closeMenu();
      if (id === 'btnPhysicsGuide' && (side || preview || selected)) back();
      if (id === 'returnPathParams') {
        if (!state.advOpen) {
          AppStore.patchUi({ advOpen: true }, { silent: true });
          $('advBar')?.classList.add('show');
          if (typeof updateAdvButtonLabel === 'function') updateAdvButtonLabel();
          drawer('advBar', true);
        }
        const advDetails = /** @type {HTMLDetailsElement|null} */ ($('phyAdvParamsDrawer'));
        if (advDetails) advDetails.open = true;
        const minGap = $('phyAdvMinGapMm');
        if (minGap) {
          minGap.scrollIntoView?.({ block: 'nearest' });
          minGap.focus?.({ preventScroll: true });
        }
        return;
      }
      if (id === 'btnRailGndReturn') {
        if (typeof Router !== 'undefined' && Router && typeof Router.navigate === 'function') {
          Router.navigate('gnd_return', { trigger: 'signal_menu' });
        } else {
          $('btnRailGndReturn')?.click();
        }
        return;
      }
      if (id.startsWith('btn')) $(id)?.click();
      else if (['zprofile','crosstalk'].includes(id)) return;
      else { leaveDetail(); switchRightTab(id); }
    }
    function readinessSnapshot() {
      if (typeof EngineController !== 'undefined' && typeof EngineController.getReadinessSnapshot === 'function') {
        return EngineController.getReadinessSnapshot();
      }
      const origin = typeof getValidatedBridgeBase === 'function' ? getValidatedBridgeBase() : DEFAULT_BRIDGE_URL;
      const epInfo = typeof classifyEngineEndpoint === 'function' ? classifyEngineEndpoint(origin) : null;
      const commands = typeof engineSetupCommands === 'function' ? engineSetupCommands(origin) : null;
      const ready = Boolean(state.connected);
      return {
        phase: ready ? 'READY' : 'UNAVAILABLE',
        label: ready ? '求解器引擎就绪' : '引擎未连接',
        ready,
        reason: String(state.engineBlockReason || '').trim(),
        origin,
        isLoopback: Boolean(commands),
        isRemote: Boolean(epInfo && !epInfo.isLoopback),
        isHttps: Boolean(epInfo && epInfo.isHttps),
        commands,
        hasBootstrapper: false,
        hasBundledWheel: false,
        bundledWheelName: '',
        engineVersion: state.engineDisplayVersion || state.engineVersion || '',
      };
    }
    function intro(overlay) {
      const snap = readinessSnapshot();
      const phase = snap.phase || (state.connected ? 'READY' : 'UNAVAILABLE');
      const isReady = Boolean(snap.ready || (state.connected && phase === 'PROBING'));
      const isProbing = !isReady && (phase === 'PROBING' || phase === 'STARTING' || phase === 'UPDATING' || phase === 'RECOVERING');
      const isPermission = phase === 'PERMISSION_REQUIRED';
      const isIncompatible = phase === 'INCOMPATIBLE';
      const isBlocked = !isReady && !isProbing;
      const hasBoard = Boolean(state.boardToken);
      const step1Cls = isReady ? 'is-done' : (isProbing ? 'is-probing' : 'is-blocked');
      const step2Cls = hasBoard ? 'is-done' : (isReady ? 'is-current' : 'is-pending');
      const step3Cls = (isReady && hasBoard) ? 'is-current' : 'is-pending';
      const step1Icon = isReady
        ? '<span class="phy-guide-step-num" aria-hidden="true">✓</span>'
        : isProbing
          ? '<span class="phy-guide-step-num" aria-hidden="true"><span class="eds-loader-bars"><i></i><i></i><i></i><i></i></span></span>'
          : '<span class="phy-guide-step-num" aria-hidden="true">1</span>';
      const step1Status = isReady
        ? badge((snap.isRemote ? '远程已连接' : '已连接') + (snap.engineVersion ? ' · v' + snap.engineVersion : ''), 'ok')
        : isProbing
          ? badge(snap.label || '正在检测计算环境', 'info')
          : badge(snap.label || '引擎未连接', isIncompatible ? 'warn' : 'err');
      let step1Body = '';
      if (isReady) {
        step1Body = '<div class="phy-guide-step-desc">' +
          (snap.isRemote ? '远程计算引擎已就绪，可直接同步或检查 PCB。' : '本地计算引擎已就绪，可直接同步或检查 PCB。') +
          '</div>';
      } else if (isProbing) {
        step1Body = '<div class="phy-guide-step-desc">' +
          esc(snap.reason || '正在自动连接计算引擎，就绪后即可同步 PCB…') +
          '</div>';
      } else {
        const blockReason = isPermission
          ? (snap.reason || EDA_PERMISSION_HINT)
          : isIncompatible
            ? (snap.reason || '当前引擎版本或协议不兼容，请更新计算引擎后重试。')
            : (snap.reason || '引擎未连接，请启动服务或在引擎设置中检查地址。');
        step1Body = '<div class="phy-guide-reason" role="status">' + esc(blockReason) + '</div>';
        if (!isPermission) {
          if (snap.commands) {
            const primaryCmdKey = isIncompatible ? 'install' : 'start';
            const primaryCmdText = snap.commands[primaryCmdKey];
            const cmdCaption = isIncompatible
              ? '运行下方命令更新匹配版本，再启动引擎：'
              : '已在 PowerShell 安装可直接启动；首次使用请先安装引擎：';
            const bundleHint = snap.hasBootstrapper
              ? '<div class="phy-guide-step-hint">扩展已包含引导程序，可点击「引擎设置」安装并启动。</div>'
              : snap.hasBundledWheel
                ? '<div class="phy-guide-step-hint">扩展已内置引擎包 (.whl)，可在「引擎设置」中下载。</div>'
                : '';
            const copyBtns = isIncompatible
              ? button('复制安装命令', 'id="btnPhyGuideCopyInstall" data-copy-cmd="install"', 'btn-primary') +
                button('复制启动命令', 'id="btnPhyGuideCopyStart" data-copy-cmd="start"') +
                button('复制安装 uv', 'id="btnPhyGuideCopyUv" data-copy-cmd="uv"')
              : button('复制启动命令', 'id="btnPhyGuideCopyStart" data-copy-cmd="start"') +
                button('复制安装命令', 'id="btnPhyGuideCopyInstall" data-copy-cmd="install"') +
                button('复制安装 uv', 'id="btnPhyGuideCopyUv" data-copy-cmd="uv"');
            step1Body += '<div class="phy-guide-cmd-box">' +
              '<div class="phy-guide-step-hint">' + esc(cmdCaption) + '</div>' +
              '<code class="engineCmdCode" id="phyGuidePrimaryCmd">' + esc(primaryCmdText) + '</code>' +
              '<div class="phy-guide-cmd-actions">' + copyBtns + '</div>' +
              bundleHint +
              '<div class="phy-guide-copy-status" id="phyGuideCopyStatus" role="status" aria-live="polite"></div>' +
              '</div>';
          } else {
            step1Body += '<div class="phy-guide-remote-notice" id="phyGuideRemoteNotice">' +
              '当前地址使用远程引擎或 HTTPS 代理，请在服务端检查连接。本机安装命令仅适用于 HTTP 回环地址。</div>';
          }
        }
      }
      const step2Desc = hasBoard
        ? '已加载 ' + esc(state.filename || '当前 PCB') + '。'
        : isReady
          ? '在嘉立创 EDA 中打开 PCB 后即可同步，也可打开本地文件或体验示例板。'
          : '无需等待引擎连接，点击下方「体验示例板」即可离线预览内置参考示例板。';
      const step3Desc = '自动检查压降、载流、温升与地平面回流问题，双击热点回到 EDA 定位。';
      let actionsHtml = '';
      if (isReady) {
        actionsHtml = button('同步并检查', 'data-std-click="btnPhysicsPrimary" id="btnPhyGuideSync"', 'btn-primary') +
          button('打开文件…', 'id="btnPhyGuideOpenLocal" data-std-click="btnLocalFile"') +
          button('体验示例板', 'id="btnPhyGuideDemo"') +
          button('引擎设置', 'id="btnPhyGuideEngineSetup"');
      } else if (isProbing) {
        actionsHtml = button('正在连接引擎…', 'id="btnPhyGuideSync" disabled aria-disabled="true"', 'btn-primary') +
          button('体验示例板（离线预览）', 'id="btnPhyGuideDemo" title="离线瞬时预览内置参考示例板，无需连接引擎"') +
          button('引擎设置', 'id="btnPhyGuideEngineSetup"');
      } else {
        actionsHtml = button(isPermission ? '已开启，重新检测' : '重新连接', 'id="btnPhyGuideRetry"', 'btn-primary') +
          button('体验示例板（离线预览）', 'id="btnPhyGuideDemo" title="离线瞬时预览内置参考示例板，无需连接引擎"') +
          button('引擎设置', 'id="btnPhyGuideEngineSetup"') +
          button('同步并检查', 'id="btnPhyGuideSync" disabled aria-disabled="true" title="请先连接计算引擎"');
      }
      overlay.innerHTML =
        '<div class="phy-guide-card" data-engine-phase="' + esc(phase) + '">' +
          '<h2 class="eds-ws-title">开始 PCB 检查</h2>' +
          '<ol class="phy-guide-checklist">' +
            '<li class="phy-guide-step ' + step1Cls + '" data-step="engine">' +
              '<div class="phy-guide-step-head">' + step1Icon +
                '<span class="phy-guide-step-title">连接计算引擎</span>' + step1Status + '</div>' +
              step1Body +
            '</li>' +
            '<li class="phy-guide-step ' + step2Cls + '" data-step="pcb">' +
              '<div class="phy-guide-step-head"><span class="phy-guide-step-num" aria-hidden="true">' + (hasBoard ? '✓' : '2') + '</span>' +
                '<span class="phy-guide-step-title">加载 PCB 工程</span></div>' +
              '<div class="phy-guide-step-desc">' + step2Desc + '</div>' +
            '</li>' +
            '<li class="phy-guide-step ' + step3Cls + '" data-step="check">' +
              '<div class="phy-guide-step-head"><span class="phy-guide-step-num" aria-hidden="true">3</span>' +
                '<span class="phy-guide-step-title">运行电源与回流检查</span></div>' +
              '<div class="phy-guide-step-desc">' + step3Desc + '</div>' +
            '</li>' +
          '</ol>' +
          '<div class="phy-guide-actions">' + actionsHtml + '</div>' +
        '</div>';
      const demoBtn = overlay.querySelector('#btnPhyGuideDemo');
      if (demoBtn instanceof HTMLButtonElement) {
        demoBtn.onclick = () => {
          if (state.txRunning || state.activeBusyTasks > 0) return;
          if (typeof EDS !== 'undefined' && EDS?.SpotlightGuide?.dismiss) EDS.SpotlightGuide.dismiss(false);
          if (typeof handleOpenBuiltinDemo === 'function') handleOpenBuiltinDemo();
        };
      }
      const retryBtn = overlay.querySelector('#btnPhyGuideRetry');
      if (retryBtn instanceof HTMLButtonElement) {
        retryBtn.onclick = () => {
          if (typeof EngineController !== 'undefined' && typeof EngineController.retryNow === 'function') {
            EngineController.retryNow();
          }
        };
      }
      const setupBtn = overlay.querySelector('#btnPhyGuideEngineSetup');
      if (setupBtn instanceof HTMLButtonElement) {
        setupBtn.onclick = () => {
          if (typeof EDS !== 'undefined' && EDS?.SpotlightGuide?.dismiss) EDS.SpotlightGuide.dismiss(false);
          if (typeof EngineController !== 'undefined' && typeof EngineController.open === 'function') {
            EngineController.open({ expandSetup: true });
          }
        };
      }
      if (snap.commands) {
        const copyLabels = {
          start: '已复制启动命令',
          install: '已复制引擎安装命令',
          uv: '已复制 uv 安装命令，安装后请重开终端',
        };
        const statusEl = overlay.querySelector('#phyGuideCopyStatus');
        overlay.querySelectorAll('[data-copy-cmd]').forEach((el) => {
          if (!(el instanceof HTMLButtonElement)) return;
          el.onclick = async () => {
            const cmdKey = el.dataset.copyCmd || '';
            const cmd = snap.commands?.[cmdKey];
            if (!cmd) return;
            const ok = typeof copyTextToClipboard === 'function'
              ? await copyTextToClipboard(cmd, { skipWatermark: true, source: 'setup' })
              : false;
            if (statusEl) {
              statusEl.textContent = ok ? (copyLabels[cmdKey] || '已复制命令') : ('请手动复制：' + cmd);
            }
          };
        });
      }
    }
    function sync() {
      const on = active();
      app().classList.toggle('std-physics',on);
      if (!on) {
        closeMenu();
        $('stdSide').hidden = $('stdStitchList').hidden = true;
        if ($('phyDrawerHost')) $('phyDrawerHost').hidden = true;
        if (typeof syncPhysicsDrawerChrome === 'function') syncPhysicsDrawerChrome();
        syncInspectorCollapseState();
        return;
      }
      const net = $('railSelect').value;
      if (lastBoard !== state.boardToken || lastNet !== net) {
        if (preview || (lastBoard && lastBoard !== state.boardToken)) releaseSide();
        lastBoard = state.boardToken;
        lastNet = net;
        expanded = false;
        if (selected) AppStore.clearSelection('physics');
        selected = null;
        manualCollapse = null;
      }
      app().classList.toggle('std-empty',!state.boardToken && !state.analysis && !state.activeBusyTasks);
      app().classList.toggle('std-selected',!!selected);
      app().classList.toggle('std-focused',!!selected && manualCollapse !== true);
      app().classList.toggle('std-docked',!!side);
      app().classList.toggle('std-planning',side === 'stitchDrawer');
      app().classList.toggle('std-preview',!!preview);
      if ($('phyDrawerHost')) $('phyDrawerHost').hidden = !side;
      if ($('stdSide')) $('stdSide').hidden = !preview;
      if ($('stdStitchList')) $('stdStitchList').hidden = side !== 'stitchDrawer' || !currentPlan();
      if (preview && $('edsInspectorTitle')) $('edsInspectorTitle').textContent = '检查器 · 试算方案';
      if ($('stdBack')) $('stdBack').hidden = !(selected || side || preview || expanded || state.activeRightTab !== 'overview');
      if ($('stdExpand')) {
        $('stdExpand').hidden = !(state.analysis && !state.analysisProgress && state.activeRightTab === 'overview' && (!selected || expanded) && !side);
        $('stdExpand').textContent = expanded ? '返回分组' : '展开问题';
      }
      const scanBtn = /** @type {HTMLButtonElement | null} */ ($('stdActions')?.querySelector('[data-std-click="btnQuickScanRails"]') || null);
      if (scanBtn) scanBtn.disabled = !!(state.railScanRunning || state.txRunning || !state.boardToken);
      if (typeof syncPhysicsDrawerChrome === 'function') syncPhysicsDrawerChrome();
      syncInspectorCollapseState();
    }
    function closeDrawerEl(id) {
      const el = $(id);
      if (el) el.classList.remove('show');
      if (id === 'advBar') { AppStore.patchUi({ advOpen: false }, { silent: true }); if (typeof updateAdvButtonLabel === 'function') updateAdvButtonLabel(); }
      if (id === 'intentDrawer') { AppStore.patchIntent({ intentOpen: false }, { silent: true }); if (typeof updateIntentToggleLabel === 'function') updateIntentToggleLabel(); }
      if (id === 'readinessDrawer') { AppStore.patchReadiness({ readinessOpen: false }, { silent: true }); if (typeof PhysicsReadiness !== 'undefined' && PhysicsReadiness) PhysicsReadiness.updateToggleUi(); }
      if (id === 'stitchDrawer') $('btnStitchToggle')?.setAttribute('aria-expanded','false');
    }
    function releaseSide() {
      if (side) {
        closeDrawerEl(side);
        side = null;
      }
      if ($('phyDrawerHost')) $('phyDrawerHost').hidden = true;
      if (preview) {
        preview = null;
        PhysicsComparison.close();
      }
      if ($('stdSide')) {
        $('stdSide').replaceChildren();
        $('stdSide').hidden = true;
      }
      if ($('stdStitchList')) $('stdStitchList').hidden = true;
    }
    function leaveDetail() {
      releaseSide();
      selected = null;
      expanded = false;
      manualCollapse = null;
      AppStore.patchUi({ activeTarget: null }, { silent: true });
      AppStore.clearSelection('physics');
      Router.renderInspector();
    }
    function back() {
      leaveDetail();
      switchRightTab('overview');
      $('rightBody').scrollTop = 0;
      fitPcbCanvasView();
    }
    function changeTab() {
      if (!active()) return;
      leaveDetail();
      $('rightBody').scrollTop = 0;
      scheduleHeatmapRender();
    }
    function setCollapsed(value) {
      if (value && preview) return back();
      manualCollapse = value;
      sync();
    }
    function drawer(id,open) {
      if (!active()) return;
      if (!open) {
        closeDrawerEl(id);
        if (side === id) side = null;
        if ($('phyDrawerHost')) $('phyDrawerHost').hidden = !side;
        sync();
        return;
      }
      if (side && side !== id) closeDrawerEl(side);
      if (preview) {
        preview = null;
        PhysicsComparison.close();
        $('stdSide').replaceChildren();
      }
      side = id;
      $(id)?.classList.add('show');
      if ($('phyDrawerHost')) {
        $('phyDrawerHost').hidden = false;
        $('phyDrawerHost').scrollTop = 0;
      }
      if (id === 'intentDrawer') switchRightTab('capacity');
      if (id === 'stitchDrawer') updatePlan();
      sync();
    }
    function setMode() {
      // Dual-mode layout switching is retired; keep no-op for legacy callers.
      try {
        if (localStorage.getItem(key) != null && localStorage.getItem(key) !== 'standard') {
          localStorage.removeItem(key);
        }
      } catch (_) {}
      sync();
    }
    function findings() {
      const a = state.analysis;
      if (!a) return [];
      const fallback = !Array.isArray(a.findings);
      const rows = fallback ? buildFallbackFindings(a,a.summary?.net) : a.findings;
      // The general feed can be truncated before the first layout check.
      // Raw return-path records have IDs but no category on older bridges.
      const seen = new Set(rows.map(f => f.id).filter(Boolean));
      const merged = rows.slice();
      for (const [category,items] of [['layout',a.layout_audit?.findings],['return_path',a.return_path_violations]]) {
        if (!Array.isArray(items) || (fallback && category === 'return_path')) continue;
        for (const item of items) {
          if (item.id && seen.has(item.id)) continue;
          if (item.id) seen.add(item.id);
          merged.push({...item,category});
        }
      }
      return merged;
    }
    function breakdown(items, classify) {
      const counts = new Map();
      for (const item of items) {
        const kind = classify(item);
        if (kind) counts.set(kind,(counts.get(kind)||0)+1);
      }
      return Array.from(counts,([kind,n])=>kind+' '+n+' 处').join('，');
    }
    function grouped(a) {
      const s = a.summary || {};
      const rows = findings().filter(f => normalizeSeverity(f.severity_level) !== 'ok');
      const layout = rows.filter(isLayoutFinding);
      const electrical = rows.filter(f => !isLayoutFinding(f) && f.category !== 'return_path');
      const returns = rows.filter(f => f.category === 'return_path');
      const imp = getImpedanceChecks();
      const pair = imp?.dp.find(r => !r.passed);
      const groups = [];
      const add = (title,scope,count,msg,tab,items) => {
        if (count > 0) groups.push({title,scope,count,msg,tab,items});
      };
      const net = s.net || $('railSelect').value;
      add(electrical.length === 1 && electrical[0].rule_code === 'PHY_CURRENT_DENSITY' ? '走线电流集中' : '电热与载流',
        [net,electrical.length === 1 && electrical[0].layer_display].filter(Boolean).join(' · '),
        electrical.length, electrical.length ? findingSummary(electrical[0]).title : '','electrical',electrical);
      const total = s.counts?.splits?.total ?? s.split_crossings_count ?? returns.length;
      const nets = new Set(returns.map(r=>r.net).filter(Boolean));
      add('高速回流不连续',returns.length >= total && nets.size === 1 ? [...nets][0] : '全板信号',total,
        returns.length === total ? breakdown(returns,r=>r.kind_label || translateSplitKind(r.kind)) :
          (returns[0]?.kind_label || '参考平面或换层回流异常')+'等，查看完整列表','splits',returns);
      add('布局布线风险','全板',s.layout_findings_count ?? a.layout_audit?.finding_count ?? layout.length,
        breakdown(layout,f=>/^EXTERNAL_/.test(f.rule_code) ? '接口保护' : classifyLayoutFindingBadge(f)) ||
          '查看布局与布线检查项','layout',layout);
      if (imp) add('阻抗偏差','全板信号',imp.raw.violations_count ?? [...imp.se,...imp.dp].filter(r=>r.passed===false).length,
        pair?.note || '查看单端与差分阻抗检查结果','impedance',[...imp.se,...imp.dp]);
      // Keep error groups ahead of warnings, without sorting solver-owned rows.
      for (const g of groups) {
        g.error = g.items.some(f=>normalizeSeverity(f.severity_level) === 'error');
        g.first = g.items.find(f=>normalizeSeverity(f.severity_level) === 'error') || g.items[0];
      }
      return groups.sort((l,r)=>Number(r.error)-Number(l.error));
    }
    function openGroup(group) {
      const f = group.first;
      if (group.tab === 'electrical' && group.count === 1) {
        selectFinding(f,f.id || 'std-power','finding');
        return;
      }
      if (['splits','impedance'].includes(group.tab)) return choose(group.tab);
      expanded = true;
      const nextFilters = state.issueFilters ? /** @type {Record<string, any>} */ (Object.assign({}, state.issueFilters)) : null;
      if (nextFilters) delete nextFilters.overview;
      AppStore.patchUi(
        nextFilters
          ? { overviewFindingFilter: group.tab === 'layout' ? 'layout' : 'electrical', issueFilters: nextFilters }
          : { overviewFindingFilter: group.tab === 'layout' ? 'layout' : 'electrical' },
        { silent: true }
      );
      switchRightTab('overview');
      focusFirstOverviewRow();
    }
    function verdict(groups) {
      const s = state.analysis?.summary;
      const host = $('stdVerdict');
      const g = groups[0];
      if (!s || state.analysisProgress) {
        host.textContent = state.analysisProgress?.stopped ? '检查中断 · 仅有部分结果' : s ? '正在补全检查结果…' : state.analysisProgress || state.analysisRun ? '正在检查…' : '检查结果';
        return;
      }
      const paramStale = typeof getPhysicsParamsStaleReason === 'function' ? getPhysicsParamsStaleReason() : null;
      const boardStale = state.boardDirty ? '画布已变更 · 上次结果' : null;
      const staleReason = boardStale || paramStale;
      const staleChip = s.precheck?.trial_label_zh ? badge(s.precheck.trial_label_zh, 'warn') : '';
      const env = s.safe_current_envelope;
      if (env?.summary_zh && ['exceeds', 'allocation_sensitive'].includes(env.decision)) {
        const failed = env.decision === 'exceeds';
        const summaryText = envelopeSummaryText(env);
        host.innerHTML = row(staleChip + EDS.VerdictBadge(failed ? 'fail' : 'warn',
          {label:failed ? '电流超限' : '分流待核实'}) + '<span>' + esc(summaryText) + '</span>');
        host.title = (staleReason ? staleReason + ' · ' : '') + summaryText;
        return;
      }
      if (!g && env?.summary_zh && !['warn','error'].includes(s.health_level)) {
        const summaryText = envelopeSummaryText(env);
        if (staleChip) {
          host.innerHTML = row(staleChip + '<span>' + esc(summaryText) + '</span>');
        } else {
          host.textContent = summaryText;
        }
        host.title = (staleReason ? staleReason + ' · ' : '') + summaryText;
        return;
      }
      if (!g && (s.health_basis === 'unit_current_trial' || !s.health_level)) {
        const msg = s.health_basis === 'unit_current_trial' ? '请补充负载电流以判断供电能力' : s.overall_summary || '请核对检查范围';
        if (staleChip) host.innerHTML = row(staleChip + '<span>' + esc(msg) + '</span>');
        else host.textContent = msg;
        return;
      }
      const level = g?.error || s.health_level === 'error' ? 'fail' : g || s.health_level === 'warn' ? 'warn' : 'pass';
      const text = level === 'pass' ? (s.safe_current_envelope?.decision === 'unknown' ? '供电能力待核实' : '检查通过') : level === 'fail' ? '严重' : '警告';
      const title = g ? (g.tab === 'electrical' ? (s.net || '') + ' ' : '') + g.title : '检查结果';
      host.innerHTML = row(staleChip + EDS.VerdictBadge(level,{label:text}) + '<strong>' + esc(title) + '</strong>') +
        row('<span class="eds-ws-subtitle">' + esc(g ? g.scope+' · '+g.count+' 项' : s.overall_summary || '请查看检查详情') +
        '</span>'+spacer+(g ? button(g.tab==='electrical' && g.count===1?'定位热点':'查看明细','data-open-group') : ''));
      host.title = (staleReason ? staleReason + ' · ' : '') + (s.overall_summary || title);
      if (g) host.querySelector('button').onclick = () => openGroup(g);
    }
    function beforeResults(body) {
      body.classList.remove('std-summary');
      if (!standard()) return;
      if (preview && (preview !== state.whatIfResult || state.whatIfStale ||
          state.activeRightTab !== 'patches')) {
        releaseSide();
        manualCollapse = null;
      }
      if (selected && selected.analysis !== state.analysis) {
        selected = null;
        manualCollapse = null;
        AppStore.clearSelection('physics');
      }
      sync();
      verdict(state.analysis ? grouped(state.analysis) : []);
    }
    function renderResults(body, loopSummary = '') {
      if (!standard()) return false;
      const a = state.analysis;
      const s = a.summary || {};
      if (state.activeRightTab === 'capacity') {
        const env = s.safe_current_envelope;
        body.innerHTML = env ? renderSafeCurrentEnvelopeCard(env,s.net) :
          EDS.EmptyState({description:state.analysisProgress?'等待载流结果…':'当前工况没有支路承载力结果。可检查供电端与负载配置后重新计算。'});
        bindSafeCurrentEnvelopeCard(body,env,s.net);
        return true;
      }
      if (preview && active()) {
        PhysicsComparison.results(body,preview);
        return true;
      }
      if (state.activeRightTab !== 'overview' || expanded || state.analysisProgress) return false;
      const groups = grouped(a);
      const focused = selected?.kind === 'finding' && selected.item;
      body.classList.add('std-summary');
      const list = focused ? [{title:focused.rule || '选中问题',scope:focused.net || s.net,count:1,
        msg:findingSummary(focused).title,first:focused,tab:'electrical'}] : groups;
      const html = list.map((g,i) => {
        const action = focused ? '返回总览' : g.tab==='electrical' && g.count===1 ? '定位' : '查看明细';
        const td = t=>`<td><div class="cell-main" title="${esc(t)}">${esc(t)}</div></td>`;
        return `<tr class="row-clickable${focused?' row-active':''}" data-group="${i}">${td(g.title)}${td(g.scope)}`+
          `<td>${badge(g.count,g.error?'err':'warn')}</td>${td(g.msg)}<td>${button(action,'')}</td></tr>`;
      }).join('');
      const comparison = state.comparisonResult ? button('改板前后对比','data-go-patches') : '';
      const offlineCard = state.offlineDemo
        ? '<div class="phy-offline-lock-card" id="phyOfflineLockCard" role="status">' +
            '<div class="phy-offline-lock-head">' +
              '<span>演示预览模式 · 室温 ' + esc(fmtNum(s.ambient_temp_c ?? 25, 0)) + ' °C · 负载 ' + esc(s.current_a != null ? fmtNum(s.current_a, 2) + ' A' : '预设') + '</span>' +
              '<span aria-hidden="true">🔒</span>' +
            '</div>' +
            '<div class="phy-offline-lock-foot">' +
              '<span>连接本地引擎后可修改参数并重算</span>' +
              button('连接本地引擎', 'data-offline-connect', 'btn-primary') +
            '</div>' +
          '</div>'
        : '';
      body.innerHTML = offlineCard +
        (loopSummary ? '<div class="list-meta-bar"><span>' + loopSummary + '</span></div>' : '') +
        (comparison ? row(comparison) : '') +
        (html ? '<table><thead><tr><th>检查项</th><th>检查范围</th><th>条数</th><th>主要发现</th><th>操作</th></tr></thead><tbody>'+html+'</tbody></table>' :
          EDS.EmptyState({description:s.overall_summary || '没有待显示的问题。'}));
      body.querySelector('[data-offline-connect]')?.addEventListener('click', () => {
        if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
          EngineController.open({ expandSetup: true });
        }
      });
      body.querySelector('[data-go-patches]')?.addEventListener('click',()=>choose('patches'));
      body.querySelectorAll('[data-group]').forEach(tr=>tr.onclick=()=>focused ? back() : openGroup(list[Number(tr.dataset.group)]));
      return true;
    }
    function inspector(item, targetId) {
      const section = EDS.InspectorSection;
      const fixes = findingPatches(item,true);
      const geom = typeof InspectableItems !== 'undefined' && InspectableItems
        ? InspectableItems.resolveGeometry(item)
        : null;
      const cx = geom && geom.xMm != null ? geom.xMm : item.x_mm;
      const cy = geom && geom.yMm != null ? geom.yMm : item.y_mm;
      const coords = cx != null && cy != null ? `(${fmtNum(cx,2)}, ${fmtNum(cy,2)}) mm` : '—';
      const resolvedId = targetId != null ? targetId : item.id;
      const isViaItem = item.category === 'via' || item.rule_code === 'PHY_VIA_LOAD' || item.estimated_temp_rise_c != null;
      const viaScopeNote = isViaItem
        ? '<div class="cell-sub" style="margin-top:var(--sp-1);">温升口径说明：单孔孤立绝热保守估算（未计铺铜横向导热散热），与总览「铜皮/走线场最大温升」（2.5D 电热场）物理范围不同。</div>'
        : '';
      return section('对象概要',row(severityBadgeHtml(item.severity_level)+'<strong>'+esc(item.rule || item.category || '检查项')+'</strong>')+
        row(esc([item.net,item.layer_display || item.layer,coords].filter(Boolean).join(' · '))))+
        section('问题说明',findingGuidanceHtml(item)+viaScopeNote)+
        (fixes.length ? section('建议改动',fixes.map(p=>row(esc(p.layer_display || p.layer || '') + spacer + esc(p.target_width_mm != null ?
          fmtNum(p.current_width_mm,3)+' → '+fmtNum(p.target_width_mm,3)+' mm' : p.kind_label || translatePatchKind(p.kind)))).join('')) : '')+
        section('对象操作',findingActionsHtml(item,resolvedId)+(fixes.length ?
          row(button('试算所选建议','data-std-preview','btn-primary')) : ''))+
        EDS.TechDetails('技术详情',[{label:'规则',value:item.rule_code},{label:'编号',value:item.id}]);
    }
    function select(sel) {
      if (!active()) return;
      if (!sel?.item || sel.ws !== 'physics') {
        selected = null;
        sync();
        return;
      }
      if (side || preview) releaseSide();
      selected = {...sel,analysis:state.analysis};
      manualCollapse = false;
      const item = sel.item;
      sync();
      if (sel.kind === 'finding' && !expanded && state.activeRightTab === 'overview') renderRightPane();
      if (item.rule_code === 'PHY_CURRENT_DENSITY') selectAnalysisMode('j_a_mm2');
      // InspectableController.preview already manages activeTarget, layer switching, and
      // resize-safe canvas centering when sel.entity is attached.
      if (sel.entity) return;
      if (sel.kind === 'finding') return;
      const geom = typeof InspectableItems !== 'undefined' && InspectableItems
        ? InspectableItems.resolveGeometry(item)
        : null;
      const x = geom ? geom.xMm : item.x_mm;
      const y = geom ? geom.yMm : item.y_mm;
      if (x == null || y == null) return;
      if (typeof switchLayerIfAvailable === 'function' && item.layer) switchLayerIfAvailable(item.layer);
      AppStore.patchUi({
        activeTarget: {...state.activeTarget,id:sel.id || state.activeTarget?.id || null,kind:sel.kind,xMm:x,yMm:y,layer:item.layer,net:item.net},
      }, { silent: true });
      requestAnimationFrame(()=>{ if (selected?.item === item) focusPcbCanvasAt(x,y,13); });
    }
    function highlights(thermal) {
      if (side === 'stitchDrawer') return {};
      const result = buildPcbHighlightsFromState(thermal);
      if (side === 'intentDrawer') {
        const components = (state.railRolesByNet[$('railSelect').value] || []).filter(r=>r.role !== 'ignore')
          .map(r=>({ref:r.refdes,label:r.refdes}));
        return { ...result, components, modifiedPoints: [] };
      }
      return result;
    }
    function currentPlan() {
      return state.stitchPlan?.board_token === state.boardToken ? state.stitchPlan : null;
    }
    function updatePlan() {
      if (side !== 'stitchDrawer') return;
      const plan = currentPlan();
      const host = /** @type {HTMLDivElement & {_disposeStitchList?: () => void}} */ ($('stdStitchList'));
      host.hidden = !plan;
      if (!plan) { showBlocked = false; host.replaceChildren(); return; }
      const blocked = plan.blocked || [], holes = plan.patches || [];
      const records = showBlocked ? blocked : holes;
      const tab = (key,label,current) => `<button class="tab ${current?'active':''}" data-plan="${key}">${esc(label)}</button>`;
      host.innerHTML = '<div class="pane-head"><div class="tabs tabs-flush">'+
        tab('holes','候选孔位 '+holes.length,!showBlocked)+tab('blocked','阻塞位置 '+blocked.length,showBlocked)+
        '</div><span class="field-label">○ 候选孔　× 阻塞位置</span></div>'+
        '<table><thead><tr><th>编号</th><th>网络</th><th>说明</th><th>X (mm)</th><th>Y (mm)</th><th>操作</th></tr></thead><tbody></tbody></table>';
      /** @type {NodeListOf<HTMLButtonElement>} */ (host.querySelectorAll('[data-plan]')).forEach(el=>el.onclick=()=>{
        showBlocked = el.dataset.plan === 'blocked';
        updatePlan();
      });
      let offset = 0;
      const entityForStitch = (idx) => {
        const rec = records[idx];
        if (!rec) return null;
        const p = rec.params || rec;
        if (typeof InspectableItems !== 'undefined' && InspectableItems) {
          return InspectableItems.from(
            showBlocked ? 'stitch_blocked' : 'stitch_candidate',
            Object.assign({}, rec, p),
            { index: idx, blocked: showBlocked }
          );
        }
        return null;
      };
      function append() {
        host.querySelector('[data-next]')?.remove();
        const html = records.slice(offset,offset+80).map((r,i)=>{
          const rowIdx = i + offset;
          const p = r.params || r;
          const blockedReason = typeof formatStitchBlockReason === 'function'
            ? formatStitchBlockReason(r, plan && plan.effective_rules)
            : (p.reason_zh ||
                (p.reason === 'no_common_return_site' ? '未找到共用回流孔位'
                  : p.reason === 'no_legal_stitch' ? '受净空或对侧铜皮缺失阻挡，无合法缝合孔位'
                  : p.reason === 'no_clear_fanout_or_solid_landing' ? '焊盘周边净空或对侧实铜落点不足'
                  : (p.reason === 'OUTSIDE_GROUND' || p.reason === 'outside_ground') ? '超出参考地铺铜边界'
                  : '受设计规则或铺铜边界约束阻挡'));
          const info = showBlocked ? blockedReason :
            p.signal_net || r.kind_label || translatePatchKind(r.kind);
          const ent = entityForStitch(rowIdx);
          const actHtml = ent && typeof InspectableController !== 'undefined' && InspectableController
            ? InspectableController.renderActionButtons(ent, { dataPos: rowIdx })
            : button('定位','data-pos="'+rowIdx+'"');
          return `<tr class="row-clickable" tabindex="0" data-pos-row="${rowIdx}" data-target-id="${esc(ent ? ent.id : ('stitch_' + rowIdx))}"><td>${rowIdx+1}</td><td>${esc(r.net || p.net || '')}</td><td>${esc(info||'—')}</td>`+
            `<td>${fmtNum(p.x_mm,3)}</td><td>${fmtNum(p.y_mm,3)}</td><td>${actHtml}</td></tr>`;
        }).join('');
        host.querySelector('tbody').insertAdjacentHTML('beforeend',html);
        offset += 80;
        if (offset < records.length) host.insertAdjacentHTML('beforeend',button('加载更多','data-next'));
      }
      append();
      if (host._disposeStitchList) host._disposeStitchList();
      host.onclick = ev=>{
        if (!(ev.target instanceof Element)) return;
        if (ev.target.closest('[data-next]')) append();
      };
      if (typeof InspectableController !== 'undefined' && InspectableController) {
        host._disposeStitchList = InspectableController.bindList(
          host,
          (row, btn) => {
            const rawIdx = (btn && btn.dataset.pos != null ? btn.dataset.pos : null) ??
              (row && row.dataset.posRow != null ? row.dataset.posRow : null);
            return rawIdx != null ? entityForStitch(Number(rawIdx)) : null;
          },
          { rowSelector: 'tr[data-pos-row]' }
        );
      } else {
        host.onclick = ev=>{
          if (!(ev.target instanceof Element)) return;
          if (ev.target.closest('[data-next]')) { append(); return; }
          const index = ev.target.closest('[data-pos]')?.getAttribute('data-pos');
          if (index == null) return;
          const p = records[index].params || records[index];
          AppStore.patchUi({ activeTarget: {xMm:p.x_mm,yMm:p.y_mm} }, { silent: true });
          focusPcbCanvasAt(p.x_mm,p.y_mm,8);
        };
      }
    }
    function compare(result,patches) {
      if (!active() || side || state.boardDirty || state.activeRightTab !== 'patches' || !patches.length || !currentPcbScene()) return;
      const pair = PhysicsComparison.geometry(result,patches,currentPcbScene());
      if (!pair) return;
      leaveDetail();
      manualCollapse = false;
      preview = result;
      sync();
      PhysicsComparison.open(result,patches,pair,()=>{
        releaseSide();
        manualCollapse = null;
        renderRightPane();
        Router.renderInspector();
        scheduleHeatmapRender();
      });
      return true;
    }
    function init() {
      if ($('stdBack')) $('stdBack').onclick = back;
      $('stdExpand').onclick = () => {
        if (expanded) return back();
        expanded = true;
        const nextFilters = state.issueFilters ? /** @type {Record<string, any>} */ (Object.assign({}, state.issueFilters)) : null;
        if (nextFilters) delete nextFilters.overview;
        AppStore.patchUi(
          nextFilters
            ? { overviewFindingFilter: 'all', issueFilters: nextFilters }
            : { overviewFindingFilter: 'all' },
          { silent: true }
        );
        renderRightPane();
        focusFirstOverviewRow();
      };
      const stdMenuEl = $('stdMenu');
      const hasMenuHelper = Boolean(stdMenuEl && typeof EDS !== 'undefined' && EDS?.MenuButton);
      if (hasMenuHelper) {
        EDS.MenuButton.configure(stdMenuEl, {
          triggers: [...document.querySelectorAll('[data-std-menu]')],
          visibility: 'both',
          onOpen: (trig, el) => populateMenu(trig, el),
          onClose: () => { menuButton = null; },
        });
      }
      if (stdMenuEl) {
        stdMenuEl.addEventListener('click', (ev) => {
          const filterBtn = ev.target instanceof Element ? ev.target.closest('[role="menuitemcheckbox"][data-filter]') : null;
          if (filterBtn instanceof HTMLElement) toggleDisplayFilter(filterBtn);
        });
      }
      document.addEventListener('click',ev=>{
        if (!active()) return;
        if (!(ev.target instanceof Element)) return;
        const target = ev.target.closest('[data-std-click],[data-std-menu],[data-choice]');
        if (!hasMenuHelper && target instanceof HTMLElement && target.dataset.stdMenu) return menu(target);
        if (target instanceof HTMLElement && target.dataset.stdClick) return $(target.dataset.stdClick)?.click();
        if (target instanceof HTMLElement && target.dataset.choice) return choose(target.dataset.choice);
        if (!hasMenuHelper && menuButton && !$('stdMenu')?.contains(ev.target) && !ev.target.closest('#pcbCanvasToolbar')) closeMenu();
      });
      if (!hasMenuHelper) {
        document.addEventListener('keydown',ev=>{
          if (!menuButton || ev.key !== 'Escape') return;
          ev.preventDefault();
          menuButton.focus();
          closeMenu();
        });
      }
      window.addEventListener('resize', () => closeMenu());
      Bus.on('context',sync);
      Bus.on('select',select);
      Bus.on('navigate',sync);
      sync();
    }
    return {init,standard,active,mode:()=>'standard',setMode,sync,changeTab,drawer,updatePlan,
      beforeResults,renderResults,highlights,inspector,findings,intro,showPatches,showSplits,
      collapsed:()=>manualCollapse ?? !(selected || preview),setCollapsed,compare};
  })();
