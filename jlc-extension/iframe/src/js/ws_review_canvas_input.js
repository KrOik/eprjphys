  // ===== Review 2D Canvas Pointer, Wheel & Gesture Interaction =====
  const WsReviewCanvasInput = (() => {
    function create(rt) {


    function bindCanvasInteraction(panel) {
      rt.revUi.disposeCanvasInteraction?.();
      rt.revUi.disposeCanvasInteraction = null;
      rt.revUi.invalidateRects = null;
      const cv = panel.querySelector('#wsRevCanvas');
      const stage = panel.querySelector('#wsRevStage');
      const hud = panel.querySelector('#wsRevHud');
      const coordEl = panel.querySelector('#wsRevCoord');
      const swipeHandle = panel.querySelector('#wsRevSwipeHandle');
      rt.revUi.stageObserver?.disconnect();
      if (!cv || !stage) return;

      const cvA = panel.querySelector('#wsRevCanvasA');
      const cvB = panel.querySelector('#wsRevCanvasB');
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.attachCanvasSemantics === 'function') {
        EDS.attachCanvasSemantics(cv, { label: 'PCB 设计差异对比画布', focusable: true });
        if (cvA) EDS.attachCanvasSemantics(cvA, { label: '基准版本 A 对比画布', focusable: true });
        if (cvB) EDS.attachCanvasSemantics(cvB, { label: '目标版本 B 对比画布', focusable: true });
      }
      const boundCanvases = [cv, cvA, cvB].filter(Boolean);
      let cachedStageRect = null;
      const cachedCanvasRects = new WeakMap();
      const cancelPendingMoves = [];

      const invalidateRects = () => {
        cachedStageRect = null;
        for (let i = 0; i < boundCanvases.length; i++) {
          cachedCanvasRects.delete(boundCanvases[i]);
        }
      };
      const getStageRect = () => {
        if (!cachedStageRect) cachedStageRect = stage.getBoundingClientRect();
        return cachedStageRect;
      };
      const getCanvasRect = (targetCv) => {
        let r = cachedCanvasRects.get(targetCv);
        if (!r) {
          r = targetCv.getBoundingClientRect();
          cachedCanvasRects.set(targetCv, r);
        }
        return r;
      };

      rt.revUi.invalidateRects = invalidateRects;
      if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.addEventListener('resize', invalidateRects, { passive: true });
        window.addEventListener('scroll', invalidateRects, { passive: true, capture: true });
      }
      rt.revUi.disposeCanvasInteraction = () => {
        if (rt.revUi.swipeSlider && typeof rt.revUi.swipeSlider.destroy === 'function') {
          rt.revUi.swipeSlider.destroy();
        }
        rt.revUi.swipeSlider = null;
        for (let i = 0; i < cancelPendingMoves.length; i++) {
          cancelPendingMoves[i]();
        }
        invalidateRects();
        if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
          window.removeEventListener('resize', invalidateRects);
          window.removeEventListener('scroll', invalidateRects, true);
        }
      };

      // Opening the inspector or the comparison settings resizes the drawing
      // without resizing the window. Keep the pixel grid and hit testing aligned.
      if (typeof ResizeObserver !== 'undefined') {
        rt.revUi.stageObserver = new ResizeObserver(() => {
          invalidateRects();
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
        rt.revUi.stageObserver.observe(stage);
      }

      const reviewControls = () => (
        typeof getCanvasControls === 'function'
          ? getCanvasControls()
          : { leftDrag: 'pan', middleDrag: 'pan', middleClick: 'fit_view', rightDrag: 'pan', rightClick: 'clear_selection', sideBackClick: 'view_back', sideForwardClick: 'view_forward' }
      );
      const revHistory = [];
      let revHistIdx = -1;
      const pushRevHist = () => {
        const c = state.vcs && state.vcs.diffCam;
        if (!c || !Number.isFinite(c.scale)) return;
        const snap = { ox: c.ox, oy: c.oy, scale: c.scale };
        const cur = revHistory[revHistIdx];
        if (cur && Math.abs(cur.ox - snap.ox) < 0.5 && Math.abs(cur.oy - snap.oy) < 0.5 && Math.abs(cur.scale - snap.scale) / Math.max(cur.scale, 1e-6) < 0.01) return;
        if (revHistIdx < revHistory.length - 1) revHistory.splice(revHistIdx + 1);
        revHistory.push(snap);
        if (revHistory.length > 32) revHistory.shift();
        revHistIdx = revHistory.length - 1;
      };
      const navRevHist = (delta) => {
        const next = revHistIdx + (delta < 0 ? -1 : 1);
        if (next < 0 || next >= revHistory.length) return;
        revHistIdx = next;
        const snap = revHistory[next];
        rt.resolveDeps().AppStore.patchVcs({
          diffTargetCam: null,
          diffCam: Object.assign({}, state.vcs.diffCam, { ox: snap.ox, oy: snap.oy, scale: snap.scale }),
        }, { silent: true });
        rt.scheduleDraw();
      };
      const runRevAuxAction = (action) => {
        if (!action || action === 'none') return;
        if (action === 'fit_view') {
          pushRevHist();
          rt.resolveDeps().AppStore.patchVcs({ diffFocusBox: null }, { silent: true });
          rt.fitBbox(state.vcs.diffBoardBbox, true);
          rt.scheduleDraw();
          pushRevHist();
        } else if (action === 'view_back') {
          navRevHist(-1);
        } else if (action === 'view_forward') {
          navRevHist(1);
        } else if (action === 'clear_selection') {
          rt.resolveDeps().AppStore.clearSelection?.('review');
          rt.scheduleDraw();
        }
      };

      let revActiveBtn = -1;
      const bindSingleCanvas = (targetCv) => {
        let lastHudKey = null;
        let lastHudItem = null;
        let moveFrame = 0;
        let pendingMove = null;
        const cancelPendingMove = () => {
          if (moveFrame) {
            cancelAnimationFrame(moveFrame);
            moveFrame = 0;
          }
          pendingMove = null;
        };
        cancelPendingMoves.push(cancelPendingMove);

        const processMouseMove = (ev) => {
          const diff = vcsCurrentDiff();
          if (!diff) return;
          const rect = getCanvasRect(targetCv);
          const stageRect = getStageRect();
          const sx = ev.clientX - rect.left;
          const sy = ev.clientY - rect.top;
          if (rt.revUi.dragging) {
            const dx = ev.clientX - rt.revUi.dragStart.x;
            const dy = ev.clientY - rt.revUi.dragStart.y;
            if (Math.abs(dx) > 3 || Math.abs(dy) > 3) rt.revUi.dragMoved = true;
            rt.revUi.panInteracting = true;
            rt.resolveDeps().AppStore.patchVcs({
              diffCam: Object.assign({}, state.vcs.diffCam, {
                ox: rt.revUi.dragStart.ox + dx,
                oy: rt.revUi.dragStart.oy - dy,
              }),
            }, { silent: true });
            rt.scheduleDraw();
          }
          const [wx, wy] = rt.screenToWorld(sx, sy, rect.height);
          rt.resolveDeps().AppStore.patchVcs({ diffCursorWorld: [wx, wy] }, { silent: true });
          if (coordEl) coordEl.textContent = 'X ' + wx.toFixed(2) + ' mm  Y ' + wy.toFixed(2) + ' mm';

          const ruler = rt.ensureRulerState();
          if (ruler.active) {
            ruler.snapPoint = rt.findSnapPoint(diff, wx, wy);
            rt.updateRulerStatus();
            rt.scheduleDraw();
          } else if ((state.vcs.diffMode || 'overlay') === 'side-by-side') {
            rt.scheduleDraw();
          }

          if (hud) {
            const hit = (!rt.revUi.dragging && !ruler.active) ? rt.hitTestCanvas(wx, wy) : null;
            if (hit) {
              const hitKey = hit.kind === 'pin'
                ? ('pin:' + (hit.item.pin_id || hit.index))
                : hit.kind === 'ecn'
                  ? ('ecn:' + hit.item.id)
                  : ('comp:' + hit.item.refdes);
              if (hitKey !== lastHudKey || hit.item !== lastHudItem) {
                lastHudKey = hitKey;
                lastHudItem = hit.item;
                if (hit.kind === 'pin') {
                  hud.innerHTML = '<strong>#' + escapeHtml(String(hit.index)) + ' · ' + escapeHtml(hit.item.author || 'reviewer') + '</strong>' +
                    '<div class="ws-rev-hud-sub">' + escapeHtml(hit.item.body || '') + '</div>';
                } else if (hit.kind === 'ecn') {
                  hud.innerHTML = '<strong>' + escapeHtml(hit.item.id + ' · ' + hit.item.title) + '</strong>' +
                    '<div class="ws-rev-hud-sub">' + escapeHtml(hit.item.detail) + '</div>';
                } else {
                  hud.innerHTML = '<strong>' + escapeHtml(hit.item.refdes + ' (' + (hit.item.value || '—') + ')') + '</strong>' +
                    '<div class="ws-rev-hud-sub">' + escapeHtml(hit.item.layer || '') + '</div>';
                }
              }
              const stageX = ev.clientX - stageRect.left;
              const stageY = ev.clientY - stageRect.top;
              hud.style.left = Math.min(Math.max(8, stageRect.width - 268), stageX + 12) + 'px';
              hud.style.top = Math.max(8, stageY - 8) + 'px';
              hud.classList.add('show');
            } else {
              lastHudKey = null;
              lastHudItem = null;
              hud.classList.remove('show');
            }
          }
        };

        targetCv.addEventListener('mouseenter', invalidateRects);
        targetCv.addEventListener('mousedown', (ev) => {
          if (!state.vcs.diffData) return;
          if (ev.button === 1 || ev.button === 3 || ev.button === 4) ev.preventDefault();
          const ctrl = reviewControls();
          revActiveBtn = ev.button;
          rt.revUi.dragMoved = false;
          const isPanBtn = (ev.button === 0 && ctrl.leftDrag === 'pan')
            || (ev.button === 1 && ctrl.middleDrag === 'pan')
            || (ev.button === 2 && ctrl.rightDrag === 'pan');
          if (!isPanBtn) return;
          pushRevHist();
          rt.revUi.dragging = true;
          rt.resolveDeps().AppStore.patchVcs({ diffTargetCam: null }, { silent: true });
          stage.classList.add('dragging');
          rt.revUi.dragStart = {
            x: ev.clientX,
            y: ev.clientY,
            ox: state.vcs.diffCam.ox,
            oy: state.vcs.diffCam.oy,
          };
        });
        targetCv.addEventListener('mouseup', (ev) => {
          if (ev.button === 3 || ev.button === 4) ev.preventDefault();
          if (rt.revUi.dragging && pendingMove) {
            const next = pendingMove;
            cancelPendingMove();
            processMouseMove(next);
          }
          const btn = revActiveBtn;
          revActiveBtn = -1;
          if (rt.revUi.dragMoved) {
            pushRevHist();
            return;
          }
          if (btn >= 1 && ev.button === btn) {
            const ctrl = reviewControls();
            const act = btn === 1 ? ctrl.middleClick
              : btn === 2 ? ctrl.rightClick
              : btn === 3 ? ctrl.sideBackClick
              : btn === 4 ? ctrl.sideForwardClick : 'none';
            runRevAuxAction(act);
          }
        });
        targetCv.addEventListener('auxclick', (ev) => {
          if (ev.button === 1 || ev.button === 3 || ev.button === 4) ev.preventDefault();
        });
        targetCv.addEventListener('contextmenu', (ev) => {
          const ctrl = reviewControls();
          if (ctrl.rightDrag !== 'none' || ctrl.rightClick !== 'none') ev.preventDefault();
        });

        targetCv.addEventListener('mousemove', (ev) => {
          if (!vcsCurrentDiff()) return;
          pendingMove = { clientX: ev.clientX, clientY: ev.clientY };
          if (!moveFrame) {
            moveFrame = requestAnimationFrame(() => {
              moveFrame = 0;
              const next = pendingMove;
              pendingMove = null;
              if (next) processMouseMove(next);
            });
          }
        });

        targetCv.addEventListener('mouseleave', () => {
          cancelPendingMove();
          lastHudKey = null;
          lastHudItem = null;
          rt.resolveDeps().AppStore.patchVcs({ diffCursorWorld: null }, { silent: true });
          if (hud) hud.classList.remove('show');
          const ruler = rt.ensureRulerState();
          if (ruler.active) {
            ruler.snapPoint = null;
            rt.updateRulerStatus();
          }
          if ((state.vcs.diffMode || 'overlay') === 'side-by-side' || ruler.active) {
            rt.scheduleDraw();
          }
        });

        targetCv.addEventListener('click', (ev) => {
          const diff = vcsCurrentDiff();
          if (rt.revUi.dragMoved || !diff) return;
          const rect = targetCv.getBoundingClientRect();
          const sx = ev.clientX - rect.left;
          const sy = ev.clientY - rect.top;
          const [wx, wy] = rt.screenToWorld(sx, sy, rect.height);
          const ruler = rt.ensureRulerState();
          if (ruler.active) {
            const snapped = rt.findSnapPoint(diff, wx, wy);
            const pt = snapped || { x: wx, y: wy };
            if (!ruler.p1 || (ruler.p1 && ruler.p2)) {
              ruler.p1 = pt;
              ruler.p2 = null;
            } else {
              ruler.p2 = pt;
            }
            rt.updateRulerStatus();
            rt.scheduleDraw();
            return;
          }
          const hit = rt.hitTestCanvas(wx, wy);
          if (hit && hit.kind === 'pin') {
            rt.selectPinById(hit.item.pin_id, false);
            return;
          }
          if (rt.revUi.pinMode) {
            rt.revUi.pendingPin = {
              x_mm: Number(wx.toFixed(4)),
              y_mm: Number(wy.toFixed(4)),
              ecn_id: (hit && hit.kind === 'ecn') ? hit.item.id : (rt.revUi.selectedEcnId || null),
              refdes: (hit && hit.kind === 'comp') ? hit.item.refdes : ((hit && hit.kind === 'ecn') ? (hit.item.refdes || null) : null),
              layer: (hit && hit.item && hit.item.layer) ? hit.item.layer : null,
            };
            const comp = panel.querySelector('#wsRevPinComposer');
            const coordLbl = panel.querySelector('#wsRevPinCoord');
            const pinInp = panel.querySelector('#wsRevPinInput');
            if (comp) {
              const stageRect = stage.getBoundingClientRect();
              const stageX = ev.clientX - stageRect.left;
              const stageY = ev.clientY - stageRect.top;
              comp.style.left = Math.max(8, Math.min(stageRect.width - 264, stageX + 10)) + 'px';
              comp.style.top = Math.max(8, Math.min(stageRect.height - 148, stageY + 10)) + 'px';
              if (coordLbl) coordLbl.textContent = 'X ' + wx.toFixed(2) + ', Y ' + wy.toFixed(2) + ' mm';
              if (pinInp) pinInp.value = '';
              comp.classList.add('show');
              if (pinInp) pinInp.focus();
            }
            return;
          }
          if (hit && hit.kind === 'ecn') {
            rt.selectEcnById(hit.item.id, false);
          } else if (hit && hit.kind === 'comp') {
            rt.resolveDeepSelect(hit.item.refdes);
          }
        });

        targetCv.addEventListener('wheel', (ev) => {
          if (!state.vcs.diffData) return;
          ev.preventDefault();
          rt.resolveDeps().AppStore.patchVcs({ diffTargetCam: null }, { silent: true });
          rt.revUi.wheelInteracting = true;
          rt.clearWheelSettleTimer();
          rt.revUi.wheelSettleTimer = setTimeout(() => {
            rt.revUi.wheelSettleTimer = null;
            rt.revUi.wheelInteracting = false;
            if (Router.current() === 'review' && !rt.revUi.panInteracting && !state.vcs.diffTargetCam) {
              rt.scheduleDraw();
            }
          }, rt.WHEEL_SETTLE_MS);
          const rect = targetCv.getBoundingClientRect();
          const sx = ev.clientX - rect.left;
          const sy = ev.clientY - rect.top;
          const [wx, wy] = rt.screenToWorld(sx, sy, rect.height);
          const factor = ev.deltaY < 0 ? 1.16 : 1 / 1.16;
          const nextScale = Math.max(0.4, Math.min(240, state.vcs.diffCam.scale * factor));
          rt.resolveDeps().AppStore.patchVcs({
            diffTargetCam: null,
            diffCam: Object.assign({}, state.vcs.diffCam, {
              scale: nextScale,
              ox: sx - wx * nextScale,
              oy: (rect.height - sy) - wy * nextScale,
            }),
          }, { silent: true });
          if (coordEl) coordEl.textContent = 'X ' + wx.toFixed(2) + ' mm  Y ' + wy.toFixed(2) + ' mm';
          rt.scheduleDraw();
        }, { passive: false });

        targetCv.addEventListener('keydown', (ev) => {
          if (!state.vcs.diffData) return;
          if (ev.defaultPrevented || ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey) return;
          const shortcutsApi = (typeof EDS !== 'undefined' && EDS && EDS.Shortcuts)
            || (typeof globalThis !== 'undefined' && globalThis.__EDS_SHORTCUTS__)
            || null;
          if (shortcutsApi && typeof shortcutsApi.isEditableTarget === 'function') {
            if (shortcutsApi.isEditableTarget(ev.target)) return;
          }
          if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight' || ev.key === 'ArrowUp' || ev.key === 'ArrowDown') {
            ev.preventDefault();
            const panStep = ev.shiftKey ? 120 : 40;
            const dx = ev.key === 'ArrowLeft' ? panStep : (ev.key === 'ArrowRight' ? -panStep : 0);
            const dy = ev.key === 'ArrowUp' ? -panStep : (ev.key === 'ArrowDown' ? panStep : 0);
            pushRevHist();
            rt.resolveDeps().AppStore.patchVcs({
              diffTargetCam: null,
              diffCam: Object.assign({}, state.vcs.diffCam, {
                ox: (state.vcs.diffCam.ox || 0) + dx,
                oy: (state.vcs.diffCam.oy || 0) + dy,
              }),
            });
            pushRevHist();
            rt.scheduleDraw();
            return;
          }
          if (ev.key === '+' || ev.key === '=' || ev.code === 'NumpadAdd' || ev.key === '-' || ev.code === 'NumpadSubtract') {
            ev.preventDefault();
            const zoomIn = ev.key === '+' || ev.key === '=' || ev.code === 'NumpadAdd';
            const rect = targetCv.getBoundingClientRect();
            const cw = rect.width || targetCv.clientWidth || targetCv.width || 400;
            const ch = rect.height || targetCv.clientHeight || targetCv.height || 300;
            const sx = cw * 0.5;
            const sy = ch * 0.5;
            const [wx, wy] = rt.screenToWorld(sx, sy, ch);
            const factor = zoomIn ? 1.25 : 1 / 1.25;
            const nextScale = Math.max(0.4, Math.min(240, (state.vcs.diffCam.scale || 1) * factor));
            pushRevHist();
            rt.resolveDeps().AppStore.patchVcs({
              diffTargetCam: null,
              diffCam: Object.assign({}, state.vcs.diffCam, {
                scale: nextScale,
                ox: sx - wx * nextScale,
                oy: (ch - sy) - wy * nextScale,
              }),
            });
            pushRevHist();
            rt.scheduleDraw();
            return;
          }
          if (ev.key === '0' || ev.code === 'Digit0' || ev.code === 'Numpad0') {
            ev.preventDefault();
            pushRevHist();
            rt.resolveDeps().AppStore.patchVcs({ diffFocusBox: null }, { silent: true });
            rt.fitBbox(state.vcs.diffBoardBbox, true);
            pushRevHist();
            rt.scheduleDraw();
          }
        });
      };

      boundCanvases.forEach(bindSingleCanvas);

      if (swipeHandle) {
        if (typeof EDS !== 'undefined' && EDS && typeof EDS.attachSwipeSlider === 'function') {
          rt.revUi.swipeSlider = EDS.attachSwipeSlider(swipeHandle, {
            trackEl: stage,
            min: 5,
            max: 95,
            defaultValue: 50,
            value: Math.round(Math.max(5, Math.min(95, (state.vcs.swipeFrac || 0.5) * 100))),
            label: '对比分割线位置',
            stepLeftBtn: panel.querySelector('#wsRevSwipeLeft'),
            centerBtn: panel.querySelector('#wsRevSwipeCenter'),
            stepRightBtn: panel.querySelector('#wsRevSwipeRight'),
            onChange: (_pct, frac) => {
              rt.resolveDeps().AppStore.patchVcs({ swipeFrac: frac }, { silent: true });
              rt.scheduleDraw();
            },
          });
        }
        swipeHandle.addEventListener('mousedown', (ev) => {
          ev.stopPropagation();
          ev.preventDefault();
          rt.revUi.swipeDragging = true;
        });
      }
    }


    // Global mouseup/mousemove & theme/vcs bus hooks (registered once)
    if (typeof window !== 'undefined') {
      window.addEventListener('mouseup', () => {
        const wasPanInteracting = rt.revUi.panInteracting;
        rt.revUi.dragging = false;
        rt.revUi.panInteracting = false;
        rt.revUi.swipeDragging = false;
        const stage = rt.revUi.panel && rt.revUi.panel.querySelector('#wsRevStage');
        if (stage) stage.classList.remove('dragging');
        if (wasPanInteracting && !rt.revUi.wheelInteracting && !state.vcs.diffTargetCam && Router.current() === 'review') {
          rt.scheduleDraw();
        }
      });

      window.addEventListener('mousemove', (ev) => {
        if (!rt.revUi.swipeDragging || !rt.revUi.panel) return;
        const stage = rt.revUi.panel.querySelector('#wsRevStage');
        if (!stage) return;
        const rect = stage.getBoundingClientRect();
        rt.resolveDeps().AppStore.patchVcs({
          swipeFrac: Math.max(0.05, Math.min(0.95, (ev.clientX - rect.left) / Math.max(rect.width, 1))),
        }, { silent: true });
        rt.scheduleDraw();
      });
    }


    // Review-scoped keyboard shortcuts (ECN step, ruler, Escape clear ruler/isolation)
    if (typeof document !== 'undefined') {
      document.addEventListener('keydown', (ev) => {
      if (Router.current() !== 'review') return;
      if (ev.defaultPrevented || ev.isComposing) return;
      const shortcutsApi = (typeof EDS !== 'undefined' && EDS && EDS.Shortcuts)
        || (typeof globalThis !== 'undefined' && globalThis.__EDS_SHORTCUTS__)
        || null;
      if (shortcutsApi && typeof shortcutsApi.isEditableTarget === 'function') {
        if (shortcutsApi.isEditableTarget(ev.target)) return;
      } else if ((ev.target instanceof HTMLElement && ev.target.isContentEditable) ||
          (ev.target instanceof Element && ev.target.closest('input, textarea, select, [role="textbox"]'))) {
        return;
      }
      if (ev.key === 'Escape' && !ev.altKey && !ev.ctrlKey && !ev.metaKey) {
        const confirmBd = $('edsConfirmBackdrop');
        const connectBd = $('edsConnectBackdrop');
        const settingsBd = $('edsSettingsBackdrop');
        if ((confirmBd && confirmBd.classList.contains('open')) ||
            (connectBd && connectBd.classList.contains('open')) ||
            (settingsBd && settingsBd.classList.contains('open'))) {
          return;
        }
        try {
          if (document.querySelector(':popover-open')) return;
        } catch (_e) {
          // Ignore environments without :popover-open selector support
        }
        const ruler = rt.ensureRulerState();
        if (ruler.active || ruler.p1 || ruler.p2) {
          ev.preventDefault();
          rt.toggleRulerMode(false);
          return;
        }
        const iso = rt.ensureIsolationState();
        if (iso.active) {
          ev.preventDefault();
          iso.active = false;
          iso.source = 'none';
          rt.updateIsolationUi();
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        }
        return;
      }
      const cc = typeof getCanvasControls === 'function'
        ? getCanvasControls()
        : {
            singleCharShortcutsEnabled: true,
            reviewPrevEcnKey: '[',
            reviewNextEcnKey: ']',
            reviewRulerKey: 'm',
          };
      const matchOpts = { singleCharEnabled: cc.singleCharShortcutsEnabled !== false };
      if (shortcutsApi && typeof shortcutsApi.matchesEvent === 'function') {
        if (shortcutsApi.matchesEvent(ev, cc.reviewPrevEcnKey, matchOpts)) {
          ev.preventDefault();
          rt.stepEcn(-1);
        } else if (shortcutsApi.matchesEvent(ev, cc.reviewNextEcnKey, matchOpts)) {
          ev.preventDefault();
          rt.stepEcn(1);
        } else if (shortcutsApi.matchesEvent(ev, cc.reviewRulerKey, matchOpts)) {
          ev.preventDefault();
          rt.toggleRulerMode();
        }
        return;
      }
      if (ev.altKey || ev.ctrlKey || ev.metaKey || cc.singleCharShortcutsEnabled === false) return;
      if (cc.reviewPrevEcnKey && ev.key === cc.reviewPrevEcnKey) {
        ev.preventDefault();
        rt.stepEcn(-1);
      } else if (cc.reviewNextEcnKey && ev.key === cc.reviewNextEcnKey) {
        ev.preventDefault();
        rt.stepEcn(1);
      } else if (cc.reviewRulerKey && String(ev.key || '').toLowerCase() === String(cc.reviewRulerKey).toLowerCase()) {
        ev.preventDefault();
        rt.toggleRulerMode();
      }
      });
    }


    Bus.on('theme', () => {
      rt.revUi.tokens = rt.readReviewTokens();
      rt.revUi.themeRev += 1;
      rt.invalidateOffscreenCaches(false);
      if (Router.current() === 'review') rt.scheduleDraw();
    });


    Bus.on('vcs:updated', (ev) => {
      const reason = ev && ev.reason;
      const invalidated = ev?.diffChanged || reason === 'diff-invalidated';
      if (invalidated || reason === 'diff-end' || reason === 'diff-start') {
        rt.invalidateOffscreenCaches(!vcsCurrentDiff());
      }
      if (Router.current() !== 'review') return;
      if (invalidated) {
        rt.revUi.selectedEcnId = null;
        rt.revUi.selectedPinId = null;
        rt.revUi.editingPinId = null;
        rt.revUi.editingChecklistId = null;
      } else if (reason === 'review-updated' && rt.revUi.selectedPinId) {
        const pins = rt.currentReviewData().pins || [];
        if (!pins.some((p) => p.pin_id === rt.revUi.selectedPinId)) {
          const prevPinId = rt.revUi.selectedPinId;
          rt.revUi.selectedPinId = null;
          const sel = AppStore.selection;
          if (sel && sel.kind === 'pin' && sel.id === prevPinId) {
            AppStore.clearSelection('review');
          }
        }
      }
      if (invalidated || reason === 'refresh-end' || reason === 'diff-end' ||
          reason === 'diff-start' || reason === 'review-updated' || reason === 'diff-cancelled') {
        if (reason === 'diff-end' || reason === 'diff-cancelled') rt.stopDiffProgressTick();
        Router.refreshActive();
      } else {
        Router.updateToolbar();
        Router.updateBadges();
      }
    });


    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
      EpConfigBus.registerHandler('review', ['design_rules', 'layout_limits', 'power_intent', 'vcs_diff'], () => {
        if (state.vcs.diffData && !state.vcs.diffBusy) {
          rt.runReviewDiff();
        }
      });
    }

      return {
        bindCanvasInteraction,
      };
    }

    return { create };
  })();
