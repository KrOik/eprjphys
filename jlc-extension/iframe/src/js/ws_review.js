  // ===== Design Review Workspace (ws_review) — EDS v1 =====
  // Owns 2D PCB Diff canvas (Overlay/Swipe/Blink), ECN/BOM/Netlist drawer,
  // Physics Attribution MetricAtoms, Selected Change Inspector, and cross-workspace deep links.
  const WsReview = (() => {

    let activeDeps = null;


    function createFallbackStore(st) {
      const target = st && typeof st === 'object' ? st : {};
      const applyRoot = (patch) => {
        if (patch && typeof patch === 'object') Object.assign(target, patch);
        return target;
      };
      const applyVcs = (patch) => {
        if (patch && typeof patch === 'object') {
          if (!target.vcs || typeof target.vcs !== 'object') target.vcs = {};
          Object.assign(target.vcs, patch);
        }
        return target.vcs;
      };
      return {
        patchBoard: applyRoot,
        patchAnalysis: applyRoot,
        patchCanvas: applyRoot,
        patchEngine: applyRoot,
        patchVcs: applyVcs,
        patchSignoff: applyVcs,
        refresh() {},
        select() {},
        clearSelection() {},
      };
    }


    function buildDefaultDeps(overrides) {
      const o = overrides && typeof overrides === 'object' ? overrides : null;
      const st = o && o.state !== undefined ? o.state : (typeof state !== 'undefined' ? state : { vcs: {} });
      const store = (o && o.AppStore)
        || (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.patchVcs === 'function' && (!o || o.state === undefined)
          ? AppStore
          : createFallbackStore(st));
      const base = {
        state: st,
        AppStore: store,
        Router: typeof Router !== 'undefined' ? Router : { register() {}, current() { return ''; }, navigate() {}, refreshActive() {} },
        EDS: typeof EDS !== 'undefined' ? EDS : {},
        Bus: typeof Bus !== 'undefined' ? Bus : null,
        vcsCurrentDiff: typeof vcsCurrentDiff === 'function' ? vcsCurrentDiff : () => null,
        getCanvasControls: typeof getCanvasControls === 'function' ? getCanvasControls : null,
        locateTarget: typeof locateTarget === 'function' ? locateTarget : null,
      };
      return o ? Object.assign(base, o) : base;
    }


    function resolveDeps(deps) {
      if (deps && typeof deps === 'object') {
        activeDeps = buildDefaultDeps(deps);
        return activeDeps;
      }
      if (activeDeps) return activeDeps;
      return buildDefaultDeps();
    }


    function resetDeps() {
      activeDeps = null;
    }


    const revUi = {
      panel: null,
      activeTab: 'ecn', // 'ecn' | 'schematic' | 'physics' | 'bom' | 'reviews'
      drawerCollapsed: false,
      filtersCollapsed: false,
      drawerSplitter: null,
      showLabels: true,
      pinMode: false,
      pendingPin: null,
      ecnQuery: '',
      schQuery: '',
      schSheet: 'all',
      schKind: 'all', // 'all' | 'added' | 'removed' | 'modified'
      selectedSchId: null,
      schSearchTimer: null,
      bomQuery: '',
      bomDomain: 'all', // 'all' | 'bom' | 'placement' | 'netlist'
      bomKind: 'all', // 'all' | 'added' | 'removed' | 'modified'
      bomSortCol: '', // '' | 'ref' | 'kind' | 'desc' | 'delta'
      bomSortDir: 'asc', // 'asc' | 'desc'
      lastHandledOpts: null,
      pendingDeepDiff: false,
      pendingSelect: null,
      preset: null,
      project: null,
      dragging: false,
      dragMoved: false,
      panInteracting: false,
      wheelInteracting: false,
      wheelSettleTimer: null,
      swipeDragging: false,
      dragStart: { x: 0, y: 0, ox: 0, oy: 0 },
      rafId: null,
      blinkTimerId: null,
      disposeBlinkEnvListeners: null,
      tokens: null,
      themeRev: 0,
      selectedEcnId: null,
      selectedPinId: null,
      pinStatusFilter: 'all', // 'all' | 'open' | 'resolved'
      hideResolvedPins: false,
      editingPinId: null,
      editingChecklistId: null,
      inspectorFingerprint: null,
      disposeCanvasInteraction: null,
      invalidateRects: null,
      cache: {
        base: { canvas: null, diff: null, key: null, meta: null },
        head: { canvas: null, diff: null, key: null, meta: null },
        overlay: { canvas: null, diff: null, key: null, meta: null },
      },
    };

    const REVIEW_SIGNOFF_COPY = Object.freeze({
      empty: '尚未记录版本签核结论。',
      heading: '版本签核与离线审查包导入',
      authorPlaceholder: '签核人姓名',
      notePlaceholder: '签核意见（可选）',
    });

    const rt = {
      REVIEW_SIGNOFF_COPY,
      revUi,
      resolveDeps,
      resetDeps,
    };



    async function runReviewDiff(opts) {
      if (!opts?.retry && !state.vcs.headCommit && !state.vcs.commits?.length && !state.vcs.statusBusy) {
        Router.navigate('versions');
        return;
      }
      const data = await vcsRunDiff(opts);
      if (data && data === vcsCurrentDiff()) {
        if (opts?.swap) {
          const selected = data.ecn_items?.find(item => item.id === revUi.selectedEcnId);
          revUi.selectedEcnId = null;
          if (AppStore.selection?.ws === 'review') AppStore.selection = null;
          if (selected) rt.selectEcnById(selected.id, false, true);
        }
        if (revUi.pendingSelect) {
          const target = revUi.pendingSelect;
          revUi.pendingSelect = null;
          rt.resolveDeepSelect(target);
        } else if ((data.ecn_items || []).length > 0 && !revUi.selectedEcnId) {
          rt.selectEcnById(data.ecn_items[0].id, false, true);
        }
        if (Router.current() === 'review') {
          Router.refreshActive();
          setTimeout(() => {
            if (!state.vcs.diffFocusBox) rt.fitBbox(state.vcs.diffBoardBbox, false);
            rt.scheduleDraw();
          }, 0);
        }
      }
      return data;
    }


    function setPair(a, b) {
      const v = state.vcs;
      if (a === v.diffBaseRef && b === v.diffHeadRef) return;
      v.diffBaseRef = a;
      v.diffHeadRef = b;
      vcsSyncDiffState();
      v.diffFocusBox = null;
      revUi.selectedEcnId = null;
      if (!vcsCurrentDiff()) rt.invalidateOffscreenCaches(true);
      if (AppStore.selection?.ws === 'review') AppStore.selection = null;
    }


    function bindPair(panel, choices) {
      const v = state.vcs;
      function choose(mode, a, b, focus) {
        revUi.preset = mode;
        setPair(a, b);
        AppStore.refresh();
        Router.refreshActive();
        panel.querySelector(focus)?.focus();
      }
      panel.querySelectorAll('[data-preset]').forEach(btn => btn.onclick = () => {
        const mode = btn.dataset.preset;
        const pair = mode === 'live' ? ['HEAD', rt.WORK] : mode === 'recent' ?
          [choices.parent, choices.head] : [v.diffBaseRef, v.diffHeadRef];
        choose(mode, ...pair, '[data-preset="' + mode + '"]');
      });
      panel.querySelector('#wsRevSwap').onclick = async () => {
        const { diffBaseRef: base, diffHeadRef: head } = v;
        if (v.diffBusy || !base || !head || choices.resolve(base) === choices.resolve(head)) return;
        const scope = vcsDiffScopeKey();
        const preset = revUi.preset;
        revUi.preset = 'custom';
        // Retain the previous canvas until the reverse comparison commits.
        const data = await runReviewDiff({ baseRef: head, headRef: base, swap: true });
        if (!data && !v.diffBusy && scope === vcsDiffScopeKey() && v.diffBaseRef === base && v.diffHeadRef === head) {
          revUi.preset = preset;
          AppStore.refresh();
          Router.refreshActive();
        }
        panel.querySelector('#wsRevSwap')?.focus();
      };
      for (const id of ['wsRevBaseSel', 'wsRevHeadSel']) {
        const trigger = panel.querySelector('#' + id);
        const list = panel.querySelector('#' + id + 'List');
        let positionFrame;
        list.onbeforetoggle = e => {
          cancelAnimationFrame(positionFrame);
          if (e.newState !== 'open') return;
          // The native toggle event can arrive after the first paint.
          list.style.visibility = 'hidden';
          positionFrame = requestAnimationFrame(positionList);
        };
        function positionList() {
          if (!list.matches(':popover-open')) return;
          const rect = trigger.getBoundingClientRect();
          const { width, height } = list.getBoundingClientRect();
          list.style.left = Math.max(4, Math.min(rect.left, innerWidth - width - 4)) + 'px';
          list.style.top = Math.max(4, Math.min(rect.bottom + 4, innerHeight - height - 4)) + 'px';
          list.style.visibility = '';
          const target = list.querySelector('[aria-pressed=true]') || list.querySelector('button');
          if (target) {
            target.focus({ preventScroll: true });
            target.scrollIntoView({ block: 'nearest' });
          }
        }
        list.onkeydown = e => {
          if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
          e.preventDefault();
          const buttons = [...list.querySelectorAll('button')];
          const next = buttons.indexOf(e.target) + (e.key === 'ArrowDown' ? 1 : -1);
          buttons[e.key === 'Home' ? 0 : e.key === 'End' ? buttons.length - 1 :
            (next + buttons.length) % buttons.length].focus();
        };
        list.onclick = e => {
          const btn = e.target.closest('[data-choice]');
          if (!btn) return;
          const ref = choices.items[btn.dataset.choice].ref;
          choose('custom', id === 'wsRevBaseSel' ? ref : v.diffBaseRef, id === 'wsRevHeadSel' ? ref : v.diffHeadRef, '#' + id);
        };
      }
    }


    // ===== Workspace Main Render & Event Binding =====
    function renderReviewWorkspace(panel, ctx, opts) {
      revUi.drawerSplitter?.destroy?.();
      revUi.drawerSplitter = null;
      revUi.panel = panel;
      revUi.tokens = rt.readReviewTokens();

      if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) {
        rt.stopBlinkLoop();
        rt.stopDiffProgressTick();
        rt.invalidateOffscreenCaches(true);
        panel.innerHTML = EDS.OfflineDemoGuard({
          workspace: '设计审查',
          description: '当前处于离线演示预览模式（只读），2D 几何 Diff 与物理归因审查需要连接本地引擎并读取工程版本历史。可返回物理分析继续体验示例板，或连接本地引擎启用完整功能。',
        });
        EDS.bindOfflineDemoGuard(panel);
        return;
      }

      const v = state.vcs;
      const scope = vcsDiffScopeKey();
      if (revUi.project !== scope) {
        revUi.project = scope;
        revUi.autoPair = false;
        revUi.preset = null;
        revUi.pendingDeepDiff = false;
        revUi.selectedEcnId = null;
        revUi.selectedSchId = null;
        revUi.schQuery = '';
        revUi.schSheet = 'all';
        revUi.schKind = 'all';
        revUi.pendingSelect = null;
        revUi.bomQuery = '';
        revUi.bomDomain = 'all';
        revUi.bomKind = 'all';
        revUi.bomSortCol = '';
        revUi.bomSortDir = 'asc';
      }
      // Only the review workspace starts a diff for a deep link, once per navigation.
      if (opts && typeof opts === 'object' && opts !== revUi.lastHandledOpts) {
        revUi.lastHandledOpts = opts;
        revUi.pendingDeepDiff = false;
        revUi.pendingSelect = null;
        if (opts.baseRef || opts.headRef) {
          revUi.preset = 'custom';
          setPair(opts.baseRef || v.diffBaseRef, opts.headRef || v.diffHeadRef);
          if (!rt.isDiffCurrent()) {
            revUi.pendingDeepDiff = true;
          }
        }
        if (opts.select) {
          if (rt.isDiffCurrent()) {
            rt.resolveDeepSelect(opts.select);
          } else {
            revUi.pendingSelect = opts.select;
            revUi.pendingDeepDiff = true;
            if (AppStore.selection && AppStore.selection.ws === 'review' &&
                AppStore.selection.kind !== 'ecn' && AppStore.selection.kind !== 'pin') {
              AppStore.selection = null;
            }
          }
        }
      }

      // Only replace the initial project-wide suggestion, never an explicit comparison.
      const initial = v.initialDiffPair;
      v.reviewOwnsPair = true;
      v.initialDiffPair = null;
      if (!revUi.preset && !rt.isDiffCurrent() && !v.diffBusy && !opts?.select &&
          initial && initial[0] === v.diffBaseRef && initial[1] === v.diffHeadRef) {
        setPair('HEAD', rt.WORK);
      }
      const choices = rt.reviewChoices();
      if (!v.diffBusy && !opts?.select && revUi.preset !== 'custom') {
        const auto = !revUi.preset && !rt.isDiffCurrent() && (revUi.autoPair ||
          (v.diffBaseRef === 'HEAD' && v.diffHeadRef === rt.WORK));
        if (auto || revUi.preset === 'recent') {
          const recent = choices.parent && (choices.clean || revUi.preset === 'recent');
          setPair(recent ? choices.parent : 'HEAD', recent ? choices.head : rt.WORK);
          revUi.autoPair = auto;
          if (!recent && revUi.preset === 'recent') revUi.preset = null;
        }
      }
      // A comparison for a previous pair may still be finishing. Its diff-end
      // refresh will pick up the new pair. Never start a second in-flight request.
      if (revUi.pendingDeepDiff && ctx.project.connected && !v.diffBusy) {
        revUi.pendingDeepDiff = false;
        const { diffBaseRef, diffHeadRef } = v;
        setTimeout(() => {
          if (Router.current() !== 'review' || revUi.lastHandledOpts !== opts ||
              scope !== vcsDiffScopeKey() || diffBaseRef !== v.diffBaseRef || diffHeadRef !== v.diffHeadRef ||
              v.diffBusy || rt.isDiffCurrent()) return;
          runReviewDiff();
        }, 0);
      }

      const diff = vcsCurrentDiff();
      if (!diff) rt.invalidateOffscreenCaches(true);
      const diffError = !diff && !v.diffBusy && typeof vcsCurrentDiffError === 'function'
        ? vcsCurrentDiffError()
        : null;
      const ecnCount = (diff && diff.ecn_items ? diff.ecn_items.length : 0);
      const schCount = rt.getSchematicChangeCount(diff);
      const attrCount = (diff && diff.physics_attribution ? diff.physics_attribution.length : 0);
      const bd = (diff && diff.bom_diff) || {};
      const nd = (diff && diff.netlist_diff) || {};
      const bomCount = (bd.added || []).length + (bd.removed || []).length +
        (bd.modified || []).length + ((diff && diff.placement_diff) || []).length +
        (nd.added_nets || []).length + (nd.removed_nets || []).length +
        (nd.pin_reassignments || []).length;
      const pinCount = (rt.currentReviewData().pins || []).length;
      const counts = rt.countChangeSummary(diff);
      const mode = state.vcs.diffMode || 'overlay';
      const layers = rt.syncLayerFilters(diff);
      const f = rt.ensureFiltersState();
      const iso = rt.ensureIsolationState();
      const isoTarget = rt.getActiveIsolationTarget(diff);
      const ruler = rt.ensureRulerState();
      const filteredEcns = rt.getFilteredEcnItems(diff);
      const stepIdx = filteredEcns.findIndex((e) => e.id === revUi.selectedEcnId);
      const stepText = (stepIdx >= 0 ? (stepIdx + 1) : 0) + ' / ' + filteredEcns.length;
      const stepDisabled = filteredEcns.length === 0 ? ' disabled' : '';

      const layerStats = layers.map((lyr) => {
        const d = rt.countLayerDelta(diff, lyr);
        return { name: lyr, vis: rt.layerVisible(lyr), color: rt.layerColor(lyr), delta: d };
      });
      const visibleLayerCount = layerStats.filter((l) => l.vis).length;
      const quickLayers = layerStats.slice(0, 6);
      const layerPopoverRows = layerStats.map((l) => {
        const d = l.delta;
        const deltaTxt = d.total > 0 ? ('+' + d.add + '/-' + d.rem + '/~' + d.mod) : '0';
        const disp = typeof formatLayerDisplay === 'function' ? formatLayerDisplay(l.name) : l.name;
        return '<label class="ws-rev-layer-row" title="' + escapeHtml(disp) + '">' +
          '<span class="ws-rev-layer-row-left">' +
            '<input type="checkbox" data-rev-layer="' + escapeHtml(l.name) + '"' + (l.vis ? ' checked' : '') + '>' +
            '<span class="ws-rev-swatch" style="background:' + escapeHtml(l.color) + '"></span>' +
            '<span class="ws-rev-layer-name">' + escapeHtml(l.name) + '</span>' +
          '</span>' +
          '<span class="ws-rev-layer-delta' + (d.total > 0 ? ' has-diff' : '') + '">' + escapeHtml(deltaTxt) + '</span>' +
        '</label>';
      }).join('');
      const quickChipsHtml = quickLayers.map((l) => {
        const d = l.delta;
        const cntHtml = d.total > 0 ? ('<span class="ws-rev-layer-cnt">' + d.total + '</span>') : '';
        return '<button type="button" class="ws-rev-layer-chip' + (l.vis ? ' active' : '') + '" data-rev-layer-chip="' + escapeHtml(l.name) + '" aria-pressed="' + String(l.vis) + '" title="' + escapeHtml(l.name + (d.total ? (' (+' + d.add + '/-' + d.rem + '/~' + d.mod + ')') : '')) + '">' +
          '<span class="ws-rev-swatch" style="background:' + escapeHtml(l.color) + '"></span>' +
          '<span>' + escapeHtml(l.name) + '</span>' +
          cntHtml +
        '</button>';
      }).join('');
      const kindDefs = [
        { k: 'traces', l: '走线' },
        { k: 'pours', l: '铺铜' },
        { k: 'vias', l: '过孔' },
        { k: 'pads', l: '焊盘' },
        { k: 'components', l: '器件' },
        { k: 'outline', l: '板框' },
      ];
      const kindsHtml = kindDefs.map((kd) =>
        '<label class="ws-rev-chk"><input type="checkbox" data-rev-kind="' + kd.k + '"' + (f.kinds[kd.k] !== false ? ' checked' : '') + '>' + kd.l + '</label>'
      ).join('');

      const drawerBodyHtml = rt.renderDrawerBodyHtml(diff, ctx, diffError);

      const needsSnapshot = ctx.project.connected && !choices.head && !v.commits?.length && !v.statusBusy;
      const unchanged = choices.clean && choices.head && choices.resolve(v.diffBaseRef) === choices.head && v.diffHeadRef === rt.WORK;
      const stageEmptyHtml = !diff
        ? (v.diffBusy
            ? '<div class="ws-rev-stage-empty"><div class="ws-rev-diff-progress prog-bar" id="wsRevDiffProgress" data-rev-diff-progress></div></div>'
            : '<div class="ws-rev-stage-empty">' + (diffError
                ? EDS.ErrorState(diffError, { className: 'ws-rev-error-card', actions: rt.buildDiffErrorActions(diffError, 'Stage') })
                : EDS.EmptyState({
                    title: needsSnapshot ? '尚未建立快照' :
                      unchanged ? '当前设计与最近快照一致' : '尚未运行设计对比',
                    description: !ctx.project.connected ? '同步当前 PCB、打开本地工程或体验内置示例板后，面板会自动建立版本库并保存首个快照。' :
                      needsSnapshot ? '前往版本管理，提交当前设计作为首个快照。' :
                      unchanged ? '' :
                      v.commits?.length === 1 ? '已建立初始快照，可与当前设计进行对比。' :
                      '选择基准版本和对比版本，查看铜皮、过孔、元件与物理归因变化。',
                    actionHtml: ctx.project.connected
                      ? '<button type="button" class="btn btn-primary" id="wsRevEmptyRunBtn">' +
                        (needsSnapshot ? '前往版本管理' : unchanged ? '重新检查' : '运行对比') + '</button>'
                      : EDS.BoardLoadActions({ autoAnalyze: false }),
                  })) + '</div>')
        : (v.diffBusy
            ? '<div class="ws-rev-diff-progress-overlay"><div class="ws-rev-diff-progress prog-bar" id="wsRevDiffProgress" data-rev-diff-progress></div></div>'
            : '');

      panel.innerHTML =
        '<div class="ws-rev-root">' +
          '<div class="ws-rev-bar">' +
            rt.renderPair(choices) +
            '<div class="ws-rev-group">' +
              '<div class="ws-rev-seg" role="tablist" aria-label="对比视图模式">' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'overlay' ? ' active' : '') + '" role="tab" aria-selected="' + (mode === 'overlay' ? 'true' : 'false') + '" tabindex="' + (mode === 'overlay' ? '0' : '-1') + '" data-rev-mode="overlay">Overlay</button>' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'swipe' ? ' active' : '') + '" role="tab" aria-selected="' + (mode === 'swipe' ? 'true' : 'false') + '" tabindex="' + (mode === 'swipe' ? '0' : '-1') + '" data-rev-mode="swipe">Swipe</button>' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'blink' ? ' active' : '') + '" role="tab" aria-selected="' + (mode === 'blink' ? 'true' : 'false') + '" tabindex="' + (mode === 'blink' ? '0' : '-1') + '" data-rev-mode="blink">Blink</button>' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'side-by-side' ? ' active' : '') + '" role="tab" aria-selected="' + (mode === 'side-by-side' ? 'true' : 'false') + '" tabindex="' + (mode === 'side-by-side' ? '0' : '-1') + '" data-rev-mode="side-by-side">Side-by-Side</button>' +
              '</div>' +
              '<div class="ws-rev-blink' + (mode === 'blink' ? ' show' : '') + '">' +
                '<button type="button" class="btn btn-xs" id="wsRevBlinkToggle" aria-pressed="' + (state.vcs.blinkPlaying ? 'true' : 'false') + '">' + (state.vcs.blinkPlaying ? '暂停' : '播放') + '</button>' +
                '<button type="button" class="btn btn-xs" id="wsRevBlinkStep" title="手动切换 A/B 帧" aria-label="手动切换 A/B 帧">切换 A/B</button>' +
                EDS.FormField({
                  id: 'wsRevBlinkHz',
                  type: 'range',
                  label: '闪烁频率',
                  srOnly: true,
                  min: BlinkUtils.formatBlinkHzValue(BlinkUtils.MIN_HZ),
                  max: BlinkUtils.formatBlinkHzValue(BlinkUtils.MAX_HZ),
                  step: String(BlinkUtils.STEP_HZ),
                  value: BlinkUtils.formatBlinkHzValue(state.vcs.blinkHz),
                }) +
                '<span id="wsRevBlinkHzVal" class="ws-rev-blink-hz">' + escapeHtml(BlinkUtils.formatBlinkHz(state.vcs.blinkHz)) + '</span>' +
                '<span id="wsRevBlinkRole" class="eds-role-badge ' + (state.vcs.blinkShowHead ? 'role-b' : 'role-a') + '">' + (state.vcs.blinkShowHead ? 'B' : 'A') + '</span>' +
              '</div>' +
              '<div class="ws-rev-stepper" aria-label="ECN 变更步进">' +
                '<button type="button" class="btn btn-xs" id="wsRevStepPrev" title="上一项 ECN 变更 ([)"' + stepDisabled + '>‹</button>' +
                '<span id="wsRevStepCount" class="ws-rev-step-count">' + escapeHtml(stepText) + '</span>' +
                '<button type="button" class="btn btn-xs" id="wsRevStepNext" title="下一项 ECN 变更 (])"' + stepDisabled + '>›</button>' +
              '</div>' +
            '</div>' +
            '<div class="ws-rev-group">' +
              '<label class="ws-rev-chk" title="小于此位移阈值的元件坐标微调将被忽略">' +
                '<span>容差(mm)</span>' +
                '<input type="number" id="wsRevMoveTol" class="jlc-rules-cell-input" style="width:66px;" step="0.01" min="0" max="5" value="' + escapeHtml(String(state.vcs.moveToleranceMm != null ? state.vcs.moveToleranceMm : 0.05)) + '" />' +
              '</label>' +
              '<button type="button" class="btn btn-xs" id="wsRevFit">适配视图</button>' +
              '<button type="button" class="btn btn-xs' + (state.vcs.diffOnly ? ' active' : '') + '" id="wsRevDiffOnly" aria-pressed="' + (state.vcs.diffOnly ? 'true' : 'false') + '">仅变更</button>' +
              '<button type="button" class="btn btn-xs' + (revUi.showLabels ? ' active' : '') + '" id="wsRevLabels" aria-pressed="' + (revUi.showLabels ? 'true' : 'false') + '">位号</button>' +
              '<button type="button" class="btn btn-xs' + (revUi.pinMode ? ' active' : '') + '" id="wsRevPinMode" aria-pressed="' + (revUi.pinMode ? 'true' : 'false') + '" title="开启后点击画布任意坐标添加空间批注图钉">图钉批注</button>' +
              '<button type="button" class="btn btn-xs' + (iso.active && isoTarget ? ' active' : '') + '" id="wsRevIsolateBtn" aria-pressed="' + (iso.active && isoTarget ? 'true' : 'false') + '" title="隔离当前选中 ECN 的网络/位号（Esc 清除）">隔离</button>' +
              '<button type="button" class="btn btn-xs' + (ruler.active ? ' active' : '') + '" id="wsRevRuler" aria-pressed="' + (ruler.active ? 'true' : 'false') + '" title="点对点测距 (快捷键 M)">测距</button>' +
              '<button type="button" class="btn btn-xs ws-rev-adv-only' + (!revUi.filtersCollapsed ? ' active' : '') + '" id="wsRevToggleFilters" aria-controls="wsRevFilters" aria-expanded="' + String(!revUi.filtersCollapsed) + '" title="收起或展开图层筛选条">' + (revUi.filtersCollapsed ? '展开筛选 ▾' : '收起筛选 ▴') + '</button>' +
            '</div>' +
          '</div>' +

          '<div id="wsRevFilters" class="ws-rev-filters' + (revUi.filtersCollapsed ? ' collapsed' : '') + '">' +
            '<div class="ws-rev-chk-group">' +
              '<button type="button" class="btn btn-xs" id="wsRevLayersBtn" popovertarget="wsRevLayersPopover" title="按铜层与机械层精细筛选">图层 (<span id="wsRevLayersCount">' + visibleLayerCount + '/' + layerStats.length + '</span>) ▾</button>' +
              '<div popover="auto" id="wsRevLayersPopover" class="ws-rev-layers-pop" aria-label="图层筛选">' +
                '<div class="ws-rev-layers-pop-head">' +
                  '<span>铜层与机械层 (' + layerStats.length + ')</span>' +
                  '<div class="ws-rev-layers-pop-actions">' +
                    '<button type="button" class="btn btn-xs" id="wsRevLayersAll">全选</button>' +
                    '<button type="button" class="btn btn-xs" id="wsRevLayersNone">全不选</button>' +
                  '</div>' +
                '</div>' +
                '<div class="ws-rev-layers-pop-list">' + layerPopoverRows + '</div>' +
              '</div>' +
              quickChipsHtml +
              '<span class="ws-rev-filter-sep" aria-hidden="true"></span>' +
              kindsHtml +
              '<span id="wsRevIsolatePill" class="ws-rev-isolate-pill"' + (isoTarget ? '' : ' style="display:none"') + '>' +
                '<span id="wsRevIsolateLabel">' + (isoTarget ? escapeHtml('隔离: ' + isoTarget.label) : '') + '</span>' +
                '<button type="button" id="wsRevIsolateClear" title="清除画布隔离 (Esc)" aria-label="清除画布隔离">×</button>' +
              '</span>' +
            '</div>' +
            '<div class="ws-rev-legend">' +
              EDS.ChangeChip('added', String(counts.add)) +
              EDS.ChangeChip('removed', String(counts.rem)) +
              EDS.ChangeChip('modified', String(counts.mod)) +
              '<button type="button" class="btn btn-xs btn-ghost ws-rev-adv-only" id="wsRevHideFilters" title="收起图层筛选条" aria-label="收起图层筛选条">收起 ▴</button>' +
            '</div>' +
          '</div>' +

          '<div id="wsRevStage" class="ws-rev-stage' + (revUi.pinMode ? ' pin-mode' : '') + (ruler.active ? ' measuring' : '') + '">' +
            '<canvas id="wsRevCanvas" class="ws-rev-canvas' + (mode === 'side-by-side' ? ' is-hidden' : '') + '" role="img" tabindex="0" aria-label="PCB 设计差异对比画布"></canvas>' +
            '<div id="wsRevSplit" class="ws-rev-split' + (mode === 'side-by-side' ? ' show' : '') + '">' +
              '<div class="ws-rev-pane">' +
                '<canvas id="wsRevCanvasA" class="ws-rev-canvas" role="img" tabindex="0" aria-label="基准版本 A 对比画布"></canvas>' +
                '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('A') + escapeHtml(rt.shortRef(state.vcs.diffBaseRef)) + '</span>' +
              '</div>' +
              '<div class="ws-rev-pane">' +
                '<canvas id="wsRevCanvasB" class="ws-rev-canvas" role="img" tabindex="0" aria-label="目标版本 B 对比画布"></canvas>' +
                '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('B') + escapeHtml(rt.shortRef(state.vcs.diffHeadRef)) + '</span>' +
              '</div>' +
            '</div>' +
            '<div id="wsRevSwipeTags" class="ws-rev-swipe-tags' + (mode === 'swipe' && diff ? ' show' : '') + '">' +
              '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('A') + escapeHtml(rt.shortRef(state.vcs.diffBaseRef)) + '（左）</span>' +
              '<div class="ws-rev-swipe-controls" role="group" aria-label="对比分割线单点调节">' +
                '<button type="button" class="btn btn-xs" id="wsRevSwipeLeft" title="分割线向左移动" aria-label="分割线向左移动">◀</button>' +
                '<button type="button" class="btn btn-xs" id="wsRevSwipeCenter" title="分割线居中 (50%)" aria-label="分割线居中 50%">50%</button>' +
                '<button type="button" class="btn btn-xs" id="wsRevSwipeRight" title="分割线向右移动" aria-label="分割线向右移动">▶</button>' +
              '</div>' +
              '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('B') + escapeHtml(rt.shortRef(state.vcs.diffHeadRef)) + '（右）</span>' +
            '</div>' +
            '<div id="wsRevSwipeHandle" class="ws-rev-swipe-handle' + (mode === 'swipe' && diff ? ' show' : '') + '" role="slider" tabindex="0" aria-orientation="horizontal" aria-valuemin="5" aria-valuemax="95" aria-valuenow="' + Math.round(Math.max(5, Math.min(95, (state.vcs.swipeFrac || 0.5) * 100))) + '" aria-valuetext="A ' + Math.round(Math.max(5, Math.min(95, (state.vcs.swipeFrac || 0.5) * 100))) + '% / B ' + (100 - Math.round(Math.max(5, Math.min(95, (state.vcs.swipeFrac || 0.5) * 100)))) + '%" aria-label="对比分割线位置" title="拖动或使用方向键对比 A 与 B">' +
              '<div class="ws-rev-swipe-knob" aria-hidden="true">⇄</div>' +
            '</div>' +
            '<div id="wsRevHud" class="ws-rev-hud"></div>' +
            '<div id="wsRevPinComposer" class="ws-rev-pin-composer">' +
              '<div class="ws-rev-pin-composer-hdr"><span>添加图钉批注</span><span id="wsRevPinCoord"></span></div>' +
              EDS.FormField({
                id: 'wsRevPinInput',
                tag: 'textarea',
                label: '审查意见',
                srOnly: true,
                className: 'ws-rev-textarea',
                placeholder: '输入审查意见…',
                attrs: { rows: '3' },
              }) +
              '<div class="ws-rev-inline-row">' +
                '<button type="button" class="btn btn-xs btn-primary" id="wsRevPinSave">保存图钉</button>' +
                '<button type="button" class="btn btn-xs" id="wsRevPinCancel">取消</button>' +
              '</div>' +
            '</div>' +
            stageEmptyHtml +
          '</div>' +

          '<div class="ws-rev-canvas-status">' +
            '<span id="wsRevCoord">X 0.00 mm  Y 0.00 mm</span>' +
            '<span id="wsRevMeasure" class="ws-rev-measure"></span>' +
            '<span id="wsRevModeStatus">模式 ' + escapeHtml(mode.toUpperCase()) + '</span>' +
            '<span id="wsRevZoom">缩放 100%</span>' +
          '</div>' +

          '<div id="wsRevDrawerSplitter" class="eds-splitter eds-splitter-v' + (revUi.drawerCollapsed ? ' is-hidden' : '') + '" title="拖动调整变更清单高度（双击恢复默认）" aria-label="调整变更清单高度"></div>' +
          '<section id="wsRevDrawer" class="ws-rev-drawer' + (revUi.drawerCollapsed ? ' collapsed' : '') + '">' +
            '<div class="ws-rev-drawer-bar">' +
              '<div class="ws-rev-tabs" role="tablist" aria-label="变更清单分类">' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'ecn' ? ' active' : '') + '" role="tab" aria-selected="' + (revUi.activeTab === 'ecn' ? 'true' : 'false') + '" tabindex="' + (revUi.activeTab === 'ecn' ? '0' : '-1') + '" data-rev-tab="ecn">ECN 变更 (' + ecnCount + ')</button>' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'schematic' ? ' active' : '') + '" role="tab" aria-selected="' + (revUi.activeTab === 'schematic' ? 'true' : 'false') + '" tabindex="' + (revUi.activeTab === 'schematic' ? '0' : '-1') + '" data-rev-tab="schematic">原理图 (' + schCount + ')</button>' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'physics' ? ' active' : '') + '" role="tab" aria-selected="' + (revUi.activeTab === 'physics' ? 'true' : 'false') + '" tabindex="' + (revUi.activeTab === 'physics' ? '0' : '-1') + '" data-rev-tab="physics">物理归因 (' + attrCount + ')</button>' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'bom' ? ' active' : '') + '" role="tab" aria-selected="' + (revUi.activeTab === 'bom' ? 'true' : 'false') + '" tabindex="' + (revUi.activeTab === 'bom' ? '0' : '-1') + '" data-rev-tab="bom">BOM 与网表 (' + bomCount + ')</button>' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'reviews' ? ' active' : '') + '" role="tab" aria-selected="' + (revUi.activeTab === 'reviews' ? 'true' : 'false') + '" tabindex="' + (revUi.activeTab === 'reviews' ? '0' : '-1') + '" data-rev-tab="reviews">审查与签核 (' + pinCount + ')</button>' + // eds-allow: copy
              '</div>' +
              '<div class="ws-rev-drawer-right">' +
                '<div class="ws-rev-stepper" aria-label="ECN 抽屉步进">' +
                  '<button type="button" class="btn btn-xs" id="wsRevDrawerStepPrev" title="上一项 ECN 变更 ([)"' + stepDisabled + '>‹ 上一项</button>' +
                  '<span id="wsRevDrawerStepCount" class="ws-rev-step-count">' + escapeHtml(stepText) + '</span>' +
                  '<button type="button" class="btn btn-xs" id="wsRevDrawerStepNext" title="下一项 ECN 变更 (])"' + stepDisabled + '>下一项 ›</button>' +
                '</div>' +
                '<button type="button" class="btn btn-xs" id="wsRevToggleDrawer" aria-controls="wsRevDrawerBody" aria-expanded="' + String(!revUi.drawerCollapsed) + '">' + (revUi.drawerCollapsed ? '展开 ▴' : '收起 ▾') + '</button>' +
              '</div>' +
            '</div>' +
            '<div class="ws-rev-drawer-body" id="wsRevDrawerBody">' + drawerBodyHtml + '</div>' +
          '</section>' +
        '</div>';

      EDS.bindBoardLoadActions(panel, { autoAnalyze: false });
      rt.bindReviewEvents(panel, ctx, choices);
      rt.updateRulerStatus();
      if (diff) {
        setTimeout(() => {
          if (!state.vcs.diffFocusBox) rt.fitBbox(state.vcs.diffBoardBbox, false);
          rt.scheduleDraw();
        }, 0);
      }
      rt.startBlinkLoop();
    }

    Object.assign(rt, {
      createFallbackStore,
      buildDefaultDeps,
      resolveDeps,
      resetDeps,
      revUi,
      runReviewDiff,
      setPair,
      bindPair,
      renderReviewWorkspace,
    });

    if (typeof WsReviewSpatial !== 'undefined') Object.assign(rt, WsReviewSpatial.create(rt));
    if (typeof WsReviewData !== 'undefined') Object.assign(rt, WsReviewData.create(rt));
    if (typeof WsReviewBom !== 'undefined') Object.assign(rt, WsReviewBom.create(rt));
    if (typeof WsReviewCanvasDraw !== 'undefined') Object.assign(rt, WsReviewCanvasDraw.create(rt));
    if (typeof WsReviewCanvasFrame !== 'undefined') Object.assign(rt, WsReviewCanvasFrame.create(rt));
    if (typeof WsReviewSelection !== 'undefined') Object.assign(rt, WsReviewSelection.create(rt));
    if (typeof WsReviewSchematic !== 'undefined') Object.assign(rt, WsReviewSchematic.create(rt));
    if (typeof WsReviewDrawers !== 'undefined') Object.assign(rt, WsReviewDrawers.create(rt));
    if (typeof WsReviewInspector !== 'undefined') Object.assign(rt, WsReviewInspector.create(rt));
    if (typeof WsReviewEvents !== 'undefined') Object.assign(rt, WsReviewEvents.create(rt));
    if (typeof WsReviewCanvasInput !== 'undefined') Object.assign(rt, WsReviewCanvasInput.create(rt));

    // Standalone fallbacks when ws_review.js is evaluated in isolation (e.g. facade contract tests).
    function ensureFiltersState(deps) {
      if (typeof rt.ensureFiltersState === 'function') return rt.ensureFiltersState(deps);
      const d = deps ? resolveDeps(deps) : resolveDeps();
      const v = d.state.vcs;
      if (!v.filters || typeof v.filters !== 'object') {
        const nextFilters = {
          layers: {},
          kinds: { added: true, removed: true, modified: true },
          categories: { trace: true, via: true, pad: true, component: true, zone: true, other: true },
          onlyChanged: false,
        };
        d.AppStore.patchVcs({ filters: nextFilters }, { silent: true });
      }
      return v.filters;
    }

    function ensureIsolationState(deps) {
      if (typeof rt.ensureIsolationState === 'function') return rt.ensureIsolationState(deps);
      const d = deps ? resolveDeps(deps) : resolveDeps();
      const v = d.state.vcs;
      if (!v.isolation || typeof v.isolation !== 'object') {
        d.AppStore.patchVcs({ isolation: { active: false, mode: 'selected', target: null } }, { silent: true });
      }
      return v.isolation;
    }

    function ensureRulerState(deps) {
      if (typeof rt.ensureRulerState === 'function') return rt.ensureRulerState(deps);
      const d = deps ? resolveDeps(deps) : resolveDeps();
      const v = d.state.vcs;
      if (!v.ruler || typeof v.ruler !== 'object') {
        d.AppStore.patchVcs({ ruler: { active: false, p1: null, p2: null, hoverSnap: null } }, { silent: true });
      }
      return v.ruler;
    }

    function focusBbox(bbox, deps) {
      if (typeof rt.focusBbox === 'function') return rt.focusBbox(bbox, deps);
    }



    Router.register('review', {
      title: '设计审查',
      getSubtitle(ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return '离线演示模式（只读）';
        if (!ctx.project.connected) return '连接工程后进行 2D 几何 Diff 与物理归因审查';
        const diff = vcsCurrentDiff();
        if (diff) {
          const sum = diff.summary || {};
          return 'A ' + rt.shortRef(state.vcs.diffBaseRef) + ' → B ' + rt.shortRef(state.vcs.diffHeadRef) +
            ' · ' + (sum.total_changes || 0) + ' 项变更';
        }
        return '查看 PCB 设计变更';
      },
      getPrimaryAction(ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return null;
        if (!ctx.project.connected) {
          return {
            label: '选择对比基线',
            title: '请先连接工程并选择对比基线',
            onClick: () => EDS.openConnectWizard(),
          };
        }
        if (state.vcs.diffBusy) {
          return { label: '运行对比', busy: true };
        }
        if (!state.vcs.headCommit && !state.vcs.commits?.length && !state.vcs.statusBusy) {
          return { label: '前往版本管理', onClick: () => Router.navigate('versions') };
        }
        if (!state.vcs.diffBaseRef || !state.vcs.diffHeadRef) {
          return {
            label: '选择对比基线',
            title: '在上方下拉框中选择基线 A 与目标版本 B',
            onClick: () => {
              const sel = revUi.panel && revUi.panel.querySelector('#wsRevBaseSel');
              if (sel) sel.focus();
            },
          };
        }
        if (!rt.isDiffCurrent()) {
          return {
            label: '运行对比',
            title: '运行 2D 几何、BOM、网表与物理归因对比',
            onClick: () => runReviewDiff(),
          };
        }
        return {
          label: '导出 ECN',
          title: '导出 ECN 变更表 CSV',
          onClick: () => rt.exportEcnCsv(),
        };
      },
      renderSecondaryActions(slot, ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return;
        if (!ctx.project.connected) return;
        const makeBtn = (text, disabled, onClick) => {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'btn btn-xs';
          btn.textContent = text;
          btn.disabled = Boolean(disabled);
          btn.addEventListener('click', onClick);
          return btn;
        };
        if (rt.isDiffCurrent() && !state.vcs.diffBusy) {
          slot.appendChild(makeBtn('重新对比', state.vcs.diffBusy, () => runReviewDiff()));
          slot.appendChild(makeBtn(state.vcs.diffExportBusy ? '导出中…' : '导出离线报告', state.vcs.diffExportBusy, () => vcsExportVisualDiffHtml()));
        } else {
          slot.appendChild(makeBtn('刷新版本', state.vcs.statusBusy, () => vcsRefreshAll()));
        }
      },
      getBadge() {
        const diff = vcsCurrentDiff();
        if (!diff) return null;
        const sum = diff.summary || {};
        const rc = sum.risk_counts || {};
        if ((rc.critical || 0) > 0) return { text: String(rc.critical), level: 'fail' };
        if ((sum.total_changes || 0) > 0) {
          return { text: String(sum.total_changes), level: (rc.high || 0) > 0 ? 'warn' : 'info' };
        }
        return { text: '✓', level: 'pass', symbolic: true, ariaLabel: '通过' };
      },
      render: renderReviewWorkspace,
      renderInspector: rt.renderReviewInspector,
      bindInspector: rt.bindReviewInspector,
      unmount() {
        rt.stopBlinkLoop();
        revUi.disposeBlinkEnvListeners?.();
        revUi.disposeBlinkEnvListeners = null;
        rt.stopDiffProgressTick();
        rt.clearWheelSettleTimer();
        revUi.dragging = false;
        revUi.panInteracting = false;
        revUi.wheelInteracting = false;
        revUi.swipeDragging = false;
        revUi.inspectorFingerprint = null;
        revUi.disposeCanvasInteraction?.();
        revUi.disposeCanvasInteraction = null;
        revUi.invalidateRects = null;
        revUi.drawerSplitter?.destroy?.();
        revUi.drawerSplitter = null;
        revUi.stageObserver?.disconnect();
        if (revUi.rafId != null) {
          cancelAnimationFrame(revUi.rafId);
          revUi.rafId = null;
        }
        rt.invalidateOffscreenCaches(true);
      },
    });

    return {
      resolveDeps,
      resetDeps,
      ensureFiltersState,
      ensureIsolationState,
      ensureRulerState,
      focusBbox,
    };
  })();
