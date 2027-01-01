  // ===== Review Workspace Toolbar & Filter Event Bindings =====
  const WsReviewEvents = (() => {
    function create(rt) {


    function buildDiffErrorActions(errObj, suffix) {
      /** @type {Array<{ id?: string, label: string, primary?: boolean, dataAction?: string }>} */
      const actions = [
        { id: 'wsRevErrorRetry' + suffix, label: '重试对比', primary: true, dataAction: 'retry' },
      ];
      if (errObj && errObj.code === 'NO_OPEN_PROJECT') {
        actions.push({ id: 'wsRevErrorConnect' + suffix, label: '连接工程', primary: false, dataAction: 'connect' });
      } else if (errObj && errObj.code === 'CONNECTION_FAILED') {
        actions.push({ id: 'wsRevErrorEngine' + suffix, label: '检查引擎状态', primary: false, dataAction: 'engine' });
      }
      return actions;
    }


    function bindDiffErrorActions(rootEl) {
      if (!rootEl) return;
      rootEl.querySelectorAll('[data-error-action="retry"]').forEach((btn) => {
        btn.addEventListener('click', () => rt.runReviewDiff({ retry: true }));
      });
      rootEl.querySelectorAll('[data-error-action="connect"]').forEach((btn) => {
        btn.addEventListener('click', () => EDS.openConnectWizard());
      });
      rootEl.querySelectorAll('[data-error-action="engine"]').forEach((btn) => {
        btn.addEventListener('click', () => {
          if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
            EngineController.open();
          } else {
            EDS.openConnectWizard();
          }
        });
      });
    }


    function stopDiffProgressTick() {
      if (rt.revUi.diffTickTimer != null) {
        clearInterval(rt.revUi.diffTickTimer);
        rt.revUi.diffTickTimer = null;
      }
    }


    function paintDiffProgress(panel) {
      const host = panel ? panel.querySelector('[data-rev-diff-progress]') : null;
      if (!state.vcs.diffBusy || !host || host.isConnected === false) {
        stopDiffProgressTick();
        if (host && typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner && typeof ProgressiveRunner.paint === 'function') {
          ProgressiveRunner.paint(host, null);
        }
        return;
      }
      const startedAt = Number(state.vcs.diffStartedAt) || Date.now();
      const elapsedMs = Math.max(0, Date.now() - startedAt);
      const pct = Math.min(95, Math.max(8, Math.round(10 + 85 * (1 - Math.exp(-elapsedMs / 15000)))));
      const detail = 'A ' + rt.shortRef(state.vcs.diffBaseRef) + ' → B ' + rt.shortRef(state.vcs.diffHeadRef);
      if (typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner && typeof ProgressiveRunner.paint === 'function') {
        ProgressiveRunner.paint(host, {
          state: 'running',
          current_label_zh: '正在对比设计',
          current_detail_zh: detail,
          percent: pct,
          elapsed_ms: elapsedMs,
          eta_ms: null,
        }, {
          onCancel: () => {
            if (typeof vcsCancelDiff === 'function') vcsCancelDiff();
          },
        });
      }
      if (rt.revUi.diffTickTimer == null) {
        rt.revUi.diffTickTimer = setInterval(() => {
          if (!state.vcs.diffBusy || !rt.revUi.panel || Router.current() !== 'review') {
            stopDiffProgressTick();
            return;
          }
          paintDiffProgress(rt.revUi.panel);
        }, 1000);
      }
    }


    function bindReviewEvents(panel, ctx, choices) {
      rt.bindPair(panel, choices);
      paintDiffProgress(panel);

      const emptyRun = panel.querySelector('#wsRevEmptyRunBtn');
      if (emptyRun) emptyRun.addEventListener('click', () => rt.runReviewDiff());

      bindDiffErrorActions(panel);

      const modeTablist = panel.querySelector('.ws-rev-seg[role="tablist"]');
      const modeTabCtrl = modeTablist && typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function'
        ? EDS.attachTablist(modeTablist, {
          tabSelector: '[data-rev-mode]',
          onSelect: (tab) => {
            applyDiffMode(tab.getAttribute('data-rev-mode') || 'overlay', tab, true);
          },
        })
        : null;
      const applyDiffMode = (nextMode, activeBtn, preserveFocus) => {
        const d = rt.resolveDeps();
        const prevMode = d.state.vcs.diffMode || 'overlay';
        const modePatch = { diffMode: nextMode };
        if (nextMode === 'blink' && BlinkUtils.prefersReducedMotion()) {
          modePatch.blinkPlaying = false;
        }
        d.AppStore.patchVcs(modePatch);
        rt.revUi.invalidateRects?.();
        if ((prevMode === 'side-by-side') !== (nextMode === 'side-by-side')) {
          if (nextMode !== 'blink') rt.stopBlinkLoop();
          Router.refreshActive();
          if (preserveFocus) {
            const nextBtn = rt.revUi.panel && rt.revUi.panel.querySelector('[data-rev-mode="' + nextMode + '"]');
            if (nextBtn && typeof nextBtn.focus === 'function') nextBtn.focus();
          }
          requestAnimationFrame(() => {
            rt.fitBbox(state.vcs.diffFocusBox || state.vcs.diffBoardBbox, false);
            rt.scheduleDraw();
          });
          return;
        }
        const hasDiff = Boolean(vcsCurrentDiff());
        if (modeTabCtrl && activeBtn) {
          modeTabCtrl.sync(activeBtn);
        } else {
          panel.querySelectorAll('[data-rev-mode]').forEach((b) => {
            const isAct = b.getAttribute('data-rev-mode') === nextMode;
            b.classList.toggle('active', isAct);
            b.setAttribute('aria-selected', isAct ? 'true' : 'false');
            b.setAttribute('tabindex', isAct ? '0' : '-1');
          });
        }
        const blinkBar = panel.querySelector('.ws-rev-blink');
        if (blinkBar) blinkBar.classList.toggle('show', nextMode === 'blink');
        const swipeTags = panel.querySelector('#wsRevSwipeTags');
        if (swipeTags) swipeTags.classList.toggle('show', nextMode === 'swipe' && hasDiff);
        const swipeHandle = panel.querySelector('#wsRevSwipeHandle');
        if (swipeHandle) swipeHandle.classList.toggle('show', nextMode === 'swipe' && hasDiff);
        const modeStatus = panel.querySelector('#wsRevModeStatus');
        if (modeStatus) modeStatus.textContent = '模式 ' + nextMode.toUpperCase();
        if (nextMode === 'blink') {
          rt.syncBlinkControls(panel);
          rt.startBlinkLoop();
        } else {
          rt.stopBlinkLoop();
        }
        rt.scheduleDraw();
      };
      panel.querySelectorAll('[data-rev-mode]').forEach((btn) => {
        btn.addEventListener('click', () => {
          applyDiffMode(btn.getAttribute('data-rev-mode') || 'overlay', btn, false);
        });
      });

      const stepPrevBtns = [panel.querySelector('#wsRevStepPrev'), panel.querySelector('#wsRevDrawerStepPrev')];
      const stepNextBtns = [panel.querySelector('#wsRevStepNext'), panel.querySelector('#wsRevDrawerStepNext')];
      stepPrevBtns.forEach((b) => { if (b) b.addEventListener('click', () => rt.stepEcn(-1)); });
      stepNextBtns.forEach((b) => { if (b) b.addEventListener('click', () => rt.stepEcn(1)); });

      const rulerBtn = panel.querySelector('#wsRevRuler');
      if (rulerBtn) {
        rulerBtn.addEventListener('click', () => rt.toggleRulerMode());
      }

      const isoBtn = panel.querySelector('#wsRevIsolateBtn');
      if (isoBtn) {
        isoBtn.addEventListener('click', () => {
          const iso = rt.ensureIsolationState();
          const diff = vcsCurrentDiff();
          if (iso.active && rt.getActiveIsolationTarget(diff)) {
            iso.active = false;
            iso.source = 'none';
          } else if (rt.revUi.ecnQuery.trim()) {
            iso.active = true;
            iso.source = 'search';
          } else {
            iso.active = true;
            iso.source = 'ecn';
          }
          rt.updateIsolationUi();
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
      }
      const isoClear = panel.querySelector('#wsRevIsolateClear');
      if (isoClear) {
        isoClear.addEventListener('click', () => {
          const iso = rt.ensureIsolationState();
          iso.active = false;
          iso.source = 'none';
          rt.updateIsolationUi();
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
      }

      rt.bindBlinkEnvListeners();

      const blinkToggle = panel.querySelector('#wsRevBlinkToggle');
      if (blinkToggle) {
        blinkToggle.addEventListener('click', () => {
          const nextPlaying = !state.vcs.blinkPlaying;
          rt.resolveDeps().AppStore.patchVcs({ blinkPlaying: nextPlaying }, { silent: true });
          rt.syncBlinkControls(panel);
          if (nextPlaying) rt.startBlinkLoop();
          else rt.stopBlinkLoop();
        });
      }
      const blinkStep = panel.querySelector('#wsRevBlinkStep');
      if (blinkStep) {
        blinkStep.addEventListener('click', () => {
          rt.stepBlinkFrame();
        });
      }
      const blinkHz = panel.querySelector('#wsRevBlinkHz');
      if (blinkHz) {
        blinkHz.addEventListener('input', () => {
          const clampedHz = BlinkUtils.clampBlinkHz(blinkHz.value);
          rt.resolveDeps().AppStore.patchVcs({ blinkHz: clampedHz }, { silent: true });
          rt.syncBlinkControls(panel);
        });
      }

      const moveTolInp = panel.querySelector('#wsRevMoveTol');
      if (moveTolInp) {
        moveTolInp.addEventListener('change', () => {
          const v = parseFloat(moveTolInp.value);
          if (Number.isFinite(v) && v >= 0) {
            rt.resolveDeps().AppStore.patchVcs({ moveToleranceMm: v });
            if (state.vcs.diffData && !state.vcs.diffBusy) {
              rt.runReviewDiff();
            }
          }
        });
      }
      const fitBtn = panel.querySelector('#wsRevFit');
      if (fitBtn) {
        fitBtn.addEventListener('click', () => {
          rt.resolveDeps().AppStore.patchVcs({ diffFocusBox: null }, { silent: true });
          rt.fitBbox(state.vcs.diffBoardBbox, true);
          rt.scheduleDraw();
        });
      }
      const diffOnlyBtn = panel.querySelector('#wsRevDiffOnly');
      if (diffOnlyBtn) {
        EDS.syncToggleButton(diffOnlyBtn, Boolean(state.vcs.diffOnly));
        diffOnlyBtn.addEventListener('click', () => {
          const nextDiffOnly = !state.vcs.diffOnly;
          rt.resolveDeps().AppStore.patchVcs({ diffOnly: nextDiffOnly });
          EDS.syncToggleButton(diffOnlyBtn, nextDiffOnly);
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
      }
      const labelsBtn = panel.querySelector('#wsRevLabels');
      if (labelsBtn) {
        EDS.syncToggleButton(labelsBtn, Boolean(rt.revUi.showLabels));
        labelsBtn.addEventListener('click', () => {
          rt.revUi.showLabels = !rt.revUi.showLabels;
          EDS.syncToggleButton(labelsBtn, rt.revUi.showLabels);
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
      }
      const pinModeBtn = panel.querySelector('#wsRevPinMode');
      if (pinModeBtn) {
        EDS.syncToggleButton(pinModeBtn, Boolean(rt.revUi.pinMode));
        pinModeBtn.addEventListener('click', () => {
          rt.revUi.pinMode = !rt.revUi.pinMode;
          EDS.syncToggleButton(pinModeBtn, rt.revUi.pinMode);
          const stageEl = panel.querySelector('#wsRevStage');
          if (stageEl) stageEl.classList.toggle('pin-mode', rt.revUi.pinMode);
          if (!rt.revUi.pinMode) {
            rt.revUi.pendingPin = null;
            const comp = panel.querySelector('#wsRevPinComposer');
            if (comp) comp.classList.remove('show');
          }
        });
      }
      const pinCancelBtn = panel.querySelector('#wsRevPinCancel');
      if (pinCancelBtn) {
        pinCancelBtn.addEventListener('click', () => {
          rt.revUi.pendingPin = null;
          const comp = panel.querySelector('#wsRevPinComposer');
          if (comp) comp.classList.remove('show');
        });
      }
      const pinSaveBtn = panel.querySelector('#wsRevPinSave');
      if (pinSaveBtn) {
        pinSaveBtn.addEventListener('click', async () => {
          const inp = panel.querySelector('#wsRevPinInput');
          const text = inp ? inp.value.trim() : '';
          if (!rt.revUi.pendingPin || !text) return;
          const req = Object.assign({}, rt.revUi.pendingPin, { body: text });
          rt.revUi.pendingPin = null;
          const comp = panel.querySelector('#wsRevPinComposer');
          if (comp) comp.classList.remove('show');
          if (inp) inp.value = '';
          const resp = await vcsUpsertReviewPin(req);
          if (resp && resp.pin && resp.pin.pin_id) {
            rt.selectPinById(resp.pin.pin_id, false);
          }
        });
      }

      const syncLayerFilterDom = () => {
        const f = rt.ensureFiltersState();
        const inputs = panel.querySelectorAll('[data-rev-layer]');
        let vis = 0;
        inputs.forEach((inp) => {
          if (!(inp instanceof HTMLInputElement)) return;
          const lyr = inp.getAttribute('data-rev-layer') || '';
          const on = f.layers[lyr] !== false;
          inp.checked = on;
          if (on) vis++;
        });
        panel.querySelectorAll('[data-rev-layer-chip]').forEach((chip) => {
          const lyr = chip.getAttribute('data-rev-layer-chip') || '';
          const on = f.layers[lyr] !== false;
          chip.classList.toggle('active', on);
          chip.setAttribute('aria-pressed', String(on));
        });
        const cntEl = panel.querySelector('#wsRevLayersCount');
        if (cntEl) cntEl.textContent = vis + '/' + inputs.length;
      };

      const layersTrigger = panel.querySelector('#wsRevLayersBtn');
      const layersPop = panel.querySelector('#wsRevLayersPopover');
      if (layersTrigger && layersPop) {
        let popFrame = 0;
        layersPop.addEventListener('beforetoggle', (ev) => {
          cancelAnimationFrame(popFrame);
          if (ev.newState !== 'open') return;
          layersPop.style.visibility = 'hidden';
          popFrame = requestAnimationFrame(() => {
            if (!layersPop.matches(':popover-open')) return;
            const rect = layersTrigger.getBoundingClientRect();
            const popRect = layersPop.getBoundingClientRect();
            layersPop.style.left = Math.max(4, Math.min(rect.left, window.innerWidth - popRect.width - 4)) + 'px';
            layersPop.style.top = Math.max(4, Math.min(rect.bottom + 4, window.innerHeight - popRect.height - 4)) + 'px';
            layersPop.style.visibility = '';
          });
        });
      }

      panel.querySelectorAll('[data-rev-layer]').forEach((inp) => {
        inp.addEventListener('change', () => {
          if (!(inp instanceof HTMLInputElement)) return;
          const lyr = inp.getAttribute('data-rev-layer');
          if (!lyr) return;
          const f = rt.ensureFiltersState();
          f.layers[lyr] = Boolean(inp.checked);
          syncLayerFilterDom();
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
      });

      panel.querySelectorAll('[data-rev-layer-chip]').forEach((chip) => {
        chip.addEventListener('click', () => {
          const lyr = chip.getAttribute('data-rev-layer-chip');
          if (!lyr) return;
          const f = rt.ensureFiltersState();
          f.layers[lyr] = !(f.layers[lyr] !== false);
          syncLayerFilterDom();
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
      });

      const layersAllBtn = panel.querySelector('#wsRevLayersAll');
      if (layersAllBtn) {
        layersAllBtn.addEventListener('click', () => {
          const f = rt.ensureFiltersState();
          panel.querySelectorAll('[data-rev-layer]').forEach((inp) => {
            const lyr = inp.getAttribute('data-rev-layer');
            if (lyr) f.layers[lyr] = true;
          });
          syncLayerFilterDom();
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
      }

      const layersNoneBtn = panel.querySelector('#wsRevLayersNone');
      if (layersNoneBtn) {
        layersNoneBtn.addEventListener('click', () => {
          const f = rt.ensureFiltersState();
          panel.querySelectorAll('[data-rev-layer]').forEach((inp) => {
            const lyr = inp.getAttribute('data-rev-layer');
            if (lyr) f.layers[lyr] = false;
          });
          syncLayerFilterDom();
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
      }

      panel.querySelectorAll('[data-rev-kind]').forEach((inp) => {
        inp.addEventListener('change', () => {
          if (!(inp instanceof HTMLInputElement)) return;
          const k = inp.getAttribute('data-rev-kind');
          if (!k) return;
          const f = rt.ensureFiltersState();
          f.kinds[k] = Boolean(inp.checked);
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
      });

      // Filters collapse (Advanced mode) & Standard mode options toggle canvas refit
      const setFiltersCollapsed = (collapsed) => {
        rt.revUi.filtersCollapsed = Boolean(collapsed);
        const fBar = panel.querySelector('#wsRevFilters');
        if (fBar) fBar.classList.toggle('collapsed', rt.revUi.filtersCollapsed);
        const fBtn = panel.querySelector('#wsRevToggleFilters');
        if (fBtn) {
          fBtn.classList.toggle('active', !rt.revUi.filtersCollapsed);
          fBtn.setAttribute('aria-expanded', String(!rt.revUi.filtersCollapsed));
          fBtn.textContent = rt.revUi.filtersCollapsed ? '展开筛选 ▾' : '收起筛选 ▴';
        }
        rt.refitAndDrawCanvas();
      };
      const toggleFiltersBtn = panel.querySelector('#wsRevToggleFilters');
      if (toggleFiltersBtn) {
        toggleFiltersBtn.addEventListener('click', () => setFiltersCollapsed(!rt.revUi.filtersCollapsed));
      }
      const hideFiltersBtn = panel.querySelector('#wsRevHideFilters');
      if (hideFiltersBtn) {
        hideFiltersBtn.addEventListener('click', () => setFiltersCollapsed(true));
      }
      const rootEl = panel.querySelector('.ws-rev-root');
      if (rootEl) {
        rootEl.addEventListener('click', (ev) => {
          if (ev.target && ev.target.closest('#wbReviewOptions')) {
            rt.refitAndDrawCanvas();
          }
        });
      }

      // Drawer tabs, vertical splitter & collapse
      const drawerSplitterEl = panel.querySelector('#wsRevDrawerSplitter');
      const drawerBodyEl = panel.querySelector('#wsRevDrawerBody');
      const toggleDrawer = panel.querySelector('#wsRevToggleDrawer');
      const drawerTablist = panel.querySelector('.ws-rev-tabs[role="tablist"]');
      const drawerTabCtrl = drawerTablist && typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function'
        ? EDS.attachTablist(drawerTablist, {
          tabSelector: '[data-rev-tab]',
          onSelect: (tab) => {
            applyDrawerTab(tab.getAttribute('data-rev-tab') || 'ecn', tab);
          },
        })
        : null;
      const applyDrawerTab = (nextTab, activeBtn) => {
        const wasCollapsed = rt.revUi.drawerCollapsed;
        rt.revUi.activeTab = nextTab;
        rt.revUi.drawerCollapsed = false;
        if (drawerTabCtrl && activeBtn) {
          drawerTabCtrl.sync(activeBtn);
        } else {
          panel.querySelectorAll('[data-rev-tab]').forEach((b) => {
            const isAct = b.getAttribute('data-rev-tab') === nextTab;
            b.classList.toggle('active', isAct);
            b.setAttribute('aria-selected', isAct ? 'true' : 'false');
            b.setAttribute('tabindex', isAct ? '0' : '-1');
          });
        }
        if (wasCollapsed) {
          const dr = panel.querySelector('#wsRevDrawer');
          if (dr) dr.classList.remove('collapsed');
          if (drawerSplitterEl) drawerSplitterEl.classList.remove('is-hidden');
          if (toggleDrawer) {
            toggleDrawer.setAttribute('aria-expanded', 'true');
            toggleDrawer.textContent = '收起 ▾';
          }
          rt.refitAndDrawCanvas();
        }
        if (drawerBodyEl) {
          const curCtx = typeof AppStore !== 'undefined' && AppStore && typeof AppStore.get === 'function'
            ? AppStore.get()
            : ctx;
          drawerBodyEl.innerHTML = rt.renderDrawerBodyHtml(vcsCurrentDiff(), curCtx);
          bindDiffErrorActions(drawerBodyEl);
          rt.bindBomSortHeaders(drawerBodyEl);
        }
      };
      panel.querySelectorAll('[data-rev-tab]').forEach((btn) => {
        btn.addEventListener('click', () => {
          applyDrawerTab(btn.getAttribute('data-rev-tab') || 'ecn', btn);
        });
      });
      if (drawerSplitterEl && drawerBodyEl && typeof EDS !== 'undefined' && EDS && typeof EDS.attachSplitter === 'function') {
        rt.revUi.drawerSplitter = EDS.attachSplitter(drawerSplitterEl, {
          direction: 'vertical',
          targetEl: drawerBodyEl,
          sizeEl: drawerBodyEl,
          cssVar: '--ws-rev-drawer-h',
          label: '调整变更清单高度',
          invert: true,
          min: 96,
          max: () => Math.max(200, Math.floor(((rootEl && rootEl.clientHeight) || 600) * 0.55)),
          storageKey: 'eds.split.reviewDrawer',
          onResize: () => rt.scheduleDraw(),
        });
      }
      if (toggleDrawer) {
        toggleDrawer.addEventListener('click', () => {
          rt.revUi.drawerCollapsed = !rt.revUi.drawerCollapsed;
          const dr = panel.querySelector('#wsRevDrawer');
          if (dr) dr.classList.toggle('collapsed', rt.revUi.drawerCollapsed);
          if (drawerSplitterEl) drawerSplitterEl.classList.toggle('is-hidden', rt.revUi.drawerCollapsed);
          toggleDrawer.setAttribute('aria-expanded', String(!rt.revUi.drawerCollapsed));
          toggleDrawer.textContent = rt.revUi.drawerCollapsed ? '展开 ▴' : '收起 ▾';
          rt.refitAndDrawCanvas();
        });
      }

      rt.bindDrawerBodyEvents(panel);
      rt.bindCanvasInteraction(panel);
    }

      return {
        buildDiffErrorActions,
        bindDiffErrorActions,
        stopDiffProgressTick,
        paintDiffProgress,
        bindReviewEvents,
      };
    }

    return { create };
  })();
