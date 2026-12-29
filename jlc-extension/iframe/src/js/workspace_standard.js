  const WorkspaceLayout = (() => {
    // Keep the first release's storage key and preference. Standard and advanced
    // share live controls, event handlers, validation and in-progress operations.
    const standard = () => PhysicsPanel.standard();
    const views = new Map();
    let inspectorWs = null, lastReport = null;
    const collapsed = () => PhysicsPanel.active() ? PhysicsPanel.collapsed() : inspectorWs !== Router.current();
    function setCollapsed(value) {
      if (PhysicsPanel.active()) return PhysicsPanel.setCollapsed(value);
      inspectorWs = value ? null : Router.current();
      syncInspectorCollapseState();
    }
    function button(label,id,cls='btn btn-xs') {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'wb-only ' + cls;
      b.textContent = label;
      b.id = id;
      return b;
    }
    function toggle(id,label,targets,afterChange) {
      const b = button(label,id);
      function update(open) {
        views.set(id,open);
        b.setAttribute('aria-expanded',String(open));
        b.classList.toggle('active',open);
        targets.forEach(el=>el?.classList.toggle('wb-inactive',!open));
      }
      update(views.get(id) || false);
      b.onclick = ()=>{
        update(!views.get(id));
        afterChange?.();
      };
      return b;
    }

    // Nodes keep their original location. Only the task-specific parts are
    // switched. Native hidden/disabled states always take precedence.
    function sections(id,label,groups,afterChange) {
      const bar = document.createElement('div');
      bar.className = 'wb-only wb-tabs tabs tabs-flush';
      bar.id = id;
      bar.setAttribute('role','group');
      bar.setAttribute('aria-label',label);
      const tabs = groups.filter(([, ,...parts])=>parts.some(Boolean));
      const buttons = tabs.map(([name,title])=>{
        const b = button(title,id+'-'+name,'tab');
        b.onclick = ()=>{ show(name); afterChange?.(name); };
        bar.appendChild(b);
        return b;
      });
      function show(value) {
        views.set(id,value);
        // A section shared by two views (e.g. the signoff guide) stays in one DOM location.
        const visible = new Set(tabs.find(([name])=>name===value)?.slice(2));
        tabs.forEach(([name,,...parts],i)=>{
          const match = name === value;
          buttons[i].classList.toggle('active',match);
          buttons[i].setAttribute('aria-pressed',String(match));
          parts.forEach(el=>el?.classList.toggle('wb-inactive',!visible.has(el)));
        });
      }
      const wanted = views.get(id);
      if (tabs.length) show(tabs.some(([key])=>key===wanted) ? wanted : tabs[0][0]);
      return bar;
    }

    function notifyLayoutChange(ws, source) {
      if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
        Bus.emit('layout:change', { ws, source });
      }
      if (ws === 'gnd' && typeof GndWorkbench !== 'undefined' && GndWorkbench && typeof GndWorkbench.redraw === 'function') {
        GndWorkbench.redraw();
      }
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => {
          if (ws === 'gnd' && typeof GndWorkbench !== 'undefined' && GndWorkbench && typeof GndWorkbench.redraw === 'function') {
            GndWorkbench.redraw();
          }
          try { window.dispatchEvent(new Event('resize')); } catch (_) {}
        });
      }
    }

    function review(root) {
      const bar = root.querySelector('.ws-rev-bar');
      if (!bar || $('wbReviewOptions')) return;
      const filters = root.querySelector('.ws-rev-filters');
      const tolerance = $('wsRevMoveTol').closest('label');
      const layerChecks = filters.querySelector('.ws-rev-chk-group');
      const opts = toggle('wbReviewOptions','对比设置',[tolerance,layerChecks],()=>{
        notifyLayoutChange('review','wbReviewOptions');
      });
      $('wsRevLabels').after(opts);
      // Surface change counts beside the drawing, even with filters closed.
      if (state.vcs.diffData) {
        const counts = filters.querySelector('.ws-rev-legend').cloneNode(true);
        counts.classList.add('wb-only');
        root.querySelector('.ws-rev-drawer-right').prepend(counts);
      }
    }
    function versions(root) {
      const sidebar = root.querySelector('.wsv-sidebar');
      if (!sidebar || $('wbVersionRefs')) return;
      const header = root.querySelector('.wsv-graph-header');
      const b = toggle('wbVersionRefs','分支与标签',[sidebar]);
      header.prepend(b);
    }
    function analytics(root) {
      const picker = root.querySelector('.wsa-filter-group');
      if (!picker || $('wbTrends')) return;
      const charts = root.querySelector('.wsa-scroll > .wsa-section');
      const compare = root.querySelector('.wsa-cmp-card')?.closest('section');
      if (!charts || !compare) return;
      // A single run still has useful values. Explain missing history once,
      // keeping the metric buttons available to inspect the first revision.
      const single = charts.querySelectorAll('[data-single-value]');
      const merged = $('chkWsaMergeRev')?.checked;
      const canCompare = /** @type {HTMLSelectElement} */ ($('wsaRevA')).options.length > 1;
      if (single.length || !canCompare) {
        const hint = charts.querySelector('.wsa-sec-meta');
        const note = document.createElement('span');
        note.className = 'wb-only wsa-sec-meta';
        note.textContent = canCompare
          ? '只有一条记录的指标显示该次签核值。点击指标查看明细。'
          : merged ? '再签核一个版本即可查看版本对比。' : '再运行一次签核即可对比两次记录。';
        hint.classList.add('wb-inactive');
        hint.after(note);
        single.forEach(card=>{
          const value = document.createElement('span');
          value.className = 'wb-only eds-trend-latest';
          value.textContent = card.dataset.singleValue;
          card.querySelector('.eds-trend-head').append(value);
          card.querySelector('.eds-empty').classList.add('wb-inactive');
        });
      }
      if (!canCompare) views.delete('wbTrends');
      const bar = sections('wbTrends','质量趋势视图',[
        ['chart','指标趋势',charts,picker],
        ['compare',merged ? '版本对比' : '签核对比',compare],
      ],()=>{root.querySelector('.wsa-scroll').scrollTop=0;});
      /** @type {HTMLButtonElement} */ (bar.querySelector('#wbTrends-compare')).disabled = !canCompare;
      picker.before(bar);
    }
    function signoff(root) {
      const guide = root.querySelector('.so-guide-details,.so-guide-card');
      const budget = root.querySelector('[data-integrity-open="margins"]');
      if (!budget || $('wbSignoff')) return; // Leave live progress and cancellation in place.
      if (lastReport !== state.vcs.ciReport) {
        views.delete('wbSignoff');
        lastReport = state.vcs.ciReport;
      }
      const gates = root.querySelector('[data-so-geometry]');
      const actions = document.createElement('div');
      actions.className = 'wb-only wb-checks';
      const check = button('3D 实体干涉核验','wbCollision');
      check.onclick = ()=>$('btnSoCollision3d')?.click();
      const mechExport = button('机械导出','wbMechanicalExport');
      mechExport.onclick = ()=>Router.navigate('mechanical_export', { trigger: 'signoff_link' });
      const margins = button(budget.textContent,'wbMargins');
      margins.onclick = ()=>budget.click();
      actions.append(margins,check,mechExport);
      if (gates) gates.querySelector('.so-gate-actions').append(actions);
      else budget.after(actions);
      const collision = root.querySelector('#soCollision3dSection');
      const kpis = root.querySelector('.so-kpi-grid')?.closest('section');
      const stages = root.querySelector('.so-stage-grid')?.closest('section');
      const issues = root.querySelector('.so-findings-controls')?.closest('section');
      const empty = root.querySelector(':scope > .eds-empty');
      const bar = sections('wbSignoff','硬件签核视图',[
        ['overview','签核总览',empty,stages,issues,guide],
        ['metrics','关键指标',kpis],
        ['checks','单项检查',actions,gates,collision],
        ['guide','流程说明',guide],
      ],()=>{root.scrollTop=0;});
      root.prepend(bar);
      if (guide?.tagName==='DETAILS') {
        bar.querySelector('#wbSignoff-guide').addEventListener('click',()=>{guide.open=true;});
      }
    }
    const panels = { review, signoff, versions, analytics };
    function mount(ws,panel) {
      if (!panels[ws]) return;
      const root = panel.firstElementChild;
      if (root) panels[ws](root);
      document.body.dataset.workArea = ws;
    }

    function filter() {
      const card = id=>$(id).closest('.flt-card');
      const params = card('fltTopology');
      const presets = card('fltPresetGrid');
      const tabs = sections('wbFilterInputs','滤波配置',[
        ['parts','器件参数',params],
        ['library','预设与自定义',presets],
      ]);
      presets.before(tabs);
      const response = card('fltBodeChart');
      response.before(sections('wbFilterPlot','响应与电路',[
        ['plot','响应曲线',response],
        ['circuit','电路原理图',card('fltSchematicHost')],
      ]));
      // After choosing a preset, show the parameters that changed.
      $('fltPresetGrid').addEventListener('click',ev=>{
        if (standard() && /** @type {Element} */ (ev.target).closest('[data-flt-preset]')) $('wbFilterInputs-parts').click();
      });
      const ports = card('fltPortPresetGrid');
      ports.before(sections('wbEsdInputs','端口防护配置',[
        ['ports','端口类型',ports],
        ['limits','选型条件',card('fltEsdVoltage')],
        ['custom','自定义器件',card('btnFltAddCustomEsd')],
      ]));
      const recs = card('fltEsdRecList');
      recs.before(sections('wbEsdResults','端口防护结果',[
        ['devices','器件推荐',recs,$('fltLcKeywordBar')],
        ['layout','布局布线要点',card('fltEsdTipsList')],
      ]));
    }
    function silk() {
      const host = document.querySelector('.silk-inspector');
      const placement = host.querySelector('.silk-insp-section');
      const vec = $('silkVecDetails');
      const tabs = sections('wbSilk','丝印检查器',[
        ['place','放置',placement],
        ['vector','矢量转换',vec],
        ['info','来源与记录',$('silkSourceCard'),$('silkHistoryCard')],
      ],name=>{
        host.scrollTop = 0;
        if (name === 'vector') vec.open = true;
      });
      host.prepend(tabs);
      // Keep fabrication warnings and the usage notice visible in every task.
      $('silkModes').addEventListener('click',ev=>{
        if (!standard()) return;
        const mode = /** @type {Element} */ (ev.target).closest('button')?.dataset.mode;
        if (mode) $(mode==='custom' ? 'wbSilk-vector' : 'wbSilk-place').click();
      });
    }
    function ground() {
      const controls = document.querySelector('.gnd-wb-ctrl-row');
      const options = toggle('wbGndOptions','求解设置',[
        ...controls.querySelectorAll('.v-sep,.check-wrap'),
        $('gndDxSelect').closest('.field-group'),$('gndMeshInfo'),$('gndAdvSolverDrawer'),
      ],()=>{
        notifyLayoutChange('gnd','wbGndOptions');
      });
      $('gndFmaxSelect').closest('.field-group').after(options);
      const map = $('gndMapPane');
      const dock = map.querySelector('.gnd-result-dock');
      const dockButton = toggle('wbGndDock','场图设置',[],()=>{
        map.classList.toggle('wb-show-dock',views.get('wbGndDock'));
        notifyLayoutChange('gnd','wbGndDock');
      });
      $('btnGndFit').before(dockButton);
      const tabs = sections('wbField','场图控制',[
        ['display','显示',dock.querySelector('.gnd-plot-setup')],
        ['scale','色标',dock.querySelector('.gnd-plot-scale')],
        ['frequency','扫频',dock.querySelector('.gnd-plot-sweep')],
      ]);
      dock.prepend(tabs);
    }
    function topology() {
      const b = button('通路与器件','wbTopoList');
      b.setAttribute('aria-controls','topoInspector');
      b.onclick = ()=>$('btnTopoInspector').click();
      $('topoSearchInput').after(b);
    }
    function syncEdition() {
      document.body.classList.toggle('wb-standard',standard());
      GndWorkbench.positionConsoleToggle();
      inspectorWs = null;
      TopologyWorkbench.syncLayout();
      syncInspectorCollapseState();
    }
    function init() {
      ground();
      topology();
      silk();
      filter();
      syncEdition();
      Bus.on('select',sel=>{
        if (!standard() || PhysicsPanel.active() || sel?.automatic) return;
        if (sel?.ws === 'signoff' && ['finding','stage'].includes(sel.kind) && views.get('wbSignoff') !== 'overview') {
          $('wbSignoff-overview')?.click();
        }
        setCollapsed(!sel || sel.ws !== Router.current());
      });
      Bus.on('navigate',({ws,prev,opts})=>{
        document.body.dataset.workArea = ws;
        if (ws === 'physics' || !standard()) return;
        if (prev!==ws) setCollapsed(!opts?.select);
      });
      Bus.on('vcs:updated',event=>{
        if (event?.reason === 'ci-start') views.delete('wbSignoff');
      });
    }
    return {init,standard,syncEdition,collapsed,setCollapsed,mount};
  })();
