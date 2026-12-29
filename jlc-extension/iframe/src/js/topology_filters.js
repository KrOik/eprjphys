  // Index the full set of parsed connections, never just the first K paths.
  function topologyCatalog(data) {
    const signals = new Map(), dataIds = new Set(), voltages = new Map(), rails = new Map();
    for (const stage of data.power_tree) {
      const v = stage.nominal_voltage_v;
      const key = v==null ? '电压未标明' : v+' V';
      if (!voltages.has(key)) voltages.set(key,[]);
      voltages.get(key).push(stage);
      rails.set(stage.rail_net,stage);
    }
    for (const e of data.edges) {
      if (e.domain!=='data') continue;
      dataIds.add(e.edge_id);
      for (const key of e.signal_groups?.length ? e.signal_groups : [e.label]) {
        if (!signals.has(key)) signals.set(key,[]);
        signals.get(key).push(e.edge_id);
      }
    }
    return {signals,dataIds,voltages,rails};
  }

  function TopologyFilters(change) {
    const names = TopologyStyles.domains;
    const bar = $('topoLayers');
    const esc = escapeHtml;
    const visible = new Set(), filters = {power:new Set(),data:new Set()};
    let target = null, catalog, entries = [];
    bar.innerHTML = Object.entries(names).map(([domain,label]) =>
      '<div class="topo-layer topo-pop" data-domain="'+domain+'">'+
      '<label class="topo-layer-chk" title="显示或隐藏'+label+'连接">'+
      '<input type="checkbox" checked aria-label="显示'+label+'" title="显示或隐藏'+label+'连接">'+
      '</label>'+
      '<button type="button" class="topo-key '+domain+'" aria-pressed="false" title="高亮'+label+'连接，再次点击取消">'+label+'</button>'+
      (domain==='clock' ? '' : '<button type="button" class="topo-filter-open" aria-expanded="false" aria-controls="topoFilter-'+domain+
        '" title="'+(domain==='power' ? '按电压或电源轨筛选' : '按协议或信号筛选')+'">▴</button>'+
        '<div id="topoFilter-'+domain+'" class="topo-menu topo-filter" hidden></div>')+'</div>').join('')+
      '<button id="btnTopoRestore" type="button" title="恢复显示全部通路并清除高亮">全部</button>';
    function row(domain,label,keys,count,detail=false) {
      const id = entries.push({domain,keys,label})-1;
      return '<div class="topo-option" data-entry="'+id+'"><label title="'+esc(label)+'"><input type="checkbox" />'+
        '<span>'+esc(label)+'</span></label><small>'+count+'</small>'+
        '<button type="button" data-action="mark" aria-pressed="false" title="高亮这些连接">高亮</button>'+
        '<button type="button" data-action="only">'+(detail ? '展开' : '单独')+'</button></div>';
    }
    function buildMenu(domain) {
      const menu = $('topoFilter-'+domain);
      if (menu.childElementCount) return;
      const compare = (a,b) => a.localeCompare(b,'zh-CN',{numeric:true});
      const header = title => '<div class="topo-filter-head"><b>'+title+'</b><button type="button" data-reset="'+domain+'">全选</button></div>';
      if (domain==='power') menu.innerHTML = header('电压 / 电源轨')+
        [...catalog.voltages].sort(([a],[b]) => (parseFloat(a)||Infinity)-(parseFloat(b)||Infinity)).map(([v,stages]) =>
          '<details'+(stages.length<=3 && catalog.rails.size<=16 ? ' open' : '')+'><summary>'+
          row('power',v,stages.map(s => s.rail_net),stages.length)+'</summary>'+
          stages.map(s => row('power',s.rail_net,[s.rail_net],s.load_refs.length,true)).join('')+'</details>').join('');
      else menu.innerHTML = header('信号 / 连接数')+
        [...catalog.signals.keys()].sort(compare).map(k => row('data',k,catalog.signals.get(k),catalog.signals.get(k).length)).join('');
      sync();
    }
    function setData(data) {
      entries = [];
      catalog = topologyCatalog(data);
      for (const domain of ['data','power']) {
        $('topoFilter-'+domain).replaceChildren();
        /** @type {HTMLButtonElement} */ (bar.querySelector('[data-domain="'+domain+'"] .topo-filter-open')).disabled =
          !(domain==='power' ? catalog.rails.size : catalog.signals.size);
      }
      reset('all');
    }
    function reset(mode) {
      visible.clear();
      for (const domain in names) if (mode==='all' || mode==='query' || mode===domain) visible.add(domain);
      filters.power.clear();
      filters.data.clear();
      target = null;
      sync();
    }
    function sync() {
      for (const layer of /** @type {NodeListOf<HTMLElement>} */ (bar.querySelectorAll('[data-domain]'))) {
        const d = layer.dataset.domain;
        layer.querySelector('input').checked = visible.has(d);
        layer.querySelector('.topo-key').setAttribute('aria-pressed',String(target?.domain===d));
        const btn = layer.querySelector('.topo-filter-open');
        if (btn) btn.textContent = (filters[d].size || '')+'▴';
      }
      for (const el of /** @type {NodeListOf<HTMLElement>} */ (bar.querySelectorAll('[data-entry]'))) {
        const item = entries[Number(el.dataset.entry)], set = filters[item.domain];
        const input = el.querySelector('input');
        const count = item.keys.filter(k => set.has(k)).length;
        input.checked = visible.has(item.domain) && (!set.size || count===item.keys.length);
        input.indeterminate = visible.has(item.domain) && count>0 && count<item.keys.length;
        el.querySelector('[data-action="mark"]').setAttribute('aria-pressed',String(target===item));
      }
    }
    function matches(e,keys) {
      return e.domain==='power' ? keys.has(e.label) || e.nets.some(n => keys.has(n) && !direct.has(n)) :
        keys.has(e.edge_id);
    }
    let direct = new Set();
    function accept(e) {
      const keys = filters[e.domain];
      return visible.has(e.domain) && (!keys?.size || matches(e,keys));
    }
    function highlight(edges) {
      if (!target) return [];
      const keys = new Set(target.keys);
      return edges.filter(e => e.domain===target.domain && (!keys.size || matches(e,keys)));
    }
    function clear() {
      if (target) { target=null; sync(); }
    }
    function notify(action,item) {
      sync();
      change(action,item);
    }
    bar.addEventListener('change',ev => {
      if (!(ev.target instanceof HTMLInputElement)) return;
      const layer = /** @type {HTMLElement} */ (ev.target.closest('[data-domain]'));
      if (!layer) return;
      const d = layer.dataset.domain, option = /** @type {HTMLElement} */ (ev.target.closest('[data-entry]'));
      target=null;
      if (!option) {
        if (ev.target.checked) visible.add(d); else visible.delete(d);
      } else {
        const {keys} = entries[Number(option.dataset.entry)];
        const all = d==='power' ? catalog.rails : catalog.dataIds;
        const set = filters[d];
        if (!set.size && visible.has(d)) for (const key of all.keys()) set.add(key);
        for (const key of keys) {
          if (ev.target.checked) set.add(key); else set.delete(key);
        }
        if (set.size) visible.add(d); else visible.delete(d);
        if (set.size===all.size) set.clear();
      }
      notify('filter');
    });
    bar.addEventListener('click',ev => {
      const btn = /** @type {HTMLElement} */ (ev.target).closest('button');
      if (!btn) return;
      if (btn.classList.contains('topo-filter-open')) {
        buildMenu(/** @type {HTMLElement} */ (btn.closest('[data-domain]')).dataset.domain);
        return;
      }
      ev.preventDefault();
      if (btn.id==='btnTopoRestore') {
        reset('all'); notify('reset'); return;
      }
      const domain = /** @type {HTMLElement} */ (btn.closest('[data-domain]')).dataset.domain;
      if (btn.dataset.reset) {
        visible.add(domain); filters[domain].clear(); target=null; notify('filter'); return;
      }
      const option = /** @type {HTMLElement} */ (btn.closest('[data-entry]'));
      const item = option ? entries[Number(option.dataset.entry)] : {domain,keys:[]};
      if (btn.dataset.action==='only') {
        reset(domain);
        filters[domain] = new Set(item.keys);
        notify('only',item);
        return;
      }
      const off = option ? target===item : target?.domain===domain && !target.keys.length;
      target = off ? null : item;
      const reveal = !visible.has(domain) || (option && filters[domain].size);
      if (reveal) {
        visible.add(domain);
        if (option) filters[domain].clear();
      }
      notify(reveal ? 'filter' : 'mark');
    });
    return {
      load(data) {
        direct = new Set(data.edges.filter(e => e.domain==='power').map(e => e.label));
        setData(data);
      },
      reset,clear,accept,highlight,visible,filters,
      markedRails:() => target?.domain==='power' ? target.keys.map(k => catalog.rails.get(k)) : [],
      active:() => Boolean(target), filtered:() => visible.size!==3 || filters.data.size || filters.power.size,
      stage:s => visible.has('power') && (!filters.power.size || filters.power.has(s.rail_net)),
    };
  }
