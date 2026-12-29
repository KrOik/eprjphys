  function renderTopologyEditor(pane, config, lines, opts) {
    const styles = TopologyStyles;
    const o = opts && typeof opts === 'object' ? opts : {};
    const select = /** @type {HTMLSelectElement | null} */ (o.selectEl || $('topoStyleProfileSelect') || $('rulesStyleProfile'));
    const profile = () => styles.selected(config);
    const esc = escapeHtml;
    const groups = lines ? styles.domains : styles.types;
    const group = lines ? 'lines' : 'cards';
    const row = (p, key) => key ? p[group][key] : p;
    const notifyChange = () => {
      if (typeof o.onChange === 'function') o.onChange(config);
      else styles.preview(config);
    };
    const rerender = () => { notifyChange(); renderTopologyEditor(pane, config, lines, o); };
    function profiles() {
      const entry = (p, id) => '<option value="' + id + '">' + esc(p.name) + '</option>';
      if (select) {
        select.innerHTML = '<optgroup label="预设">' + styles.presets.map((p, i) => entry(p, -i)).join('') + '</optgroup>' +
          (config.profiles.length ? '<optgroup label="自定义配置">' + config.profiles.map((p, i) => entry(p, i + 1)).join('') + '</optgroup>' : '') +
          '<optgroup label="配置管理"><option value="save">另存为…</option>' +
          (config.active > 0 ? '<option value="rename">重命名…</option><option value="delete">删除配置…</option>' : '') + '</optgroup>';
        select.value = String(config.active);
      }
      if ($('topoStyleName')) $('topoStyleName').textContent = profile().name;
    }
    function choice(key,field,label,options) {
      const value = row(profile(),key)[field];
      const pairs = Array.isArray(options) ? options.map(n => [n,n+' px']) : Object.entries(options);
      return '<select class="jlc-rules-unit-select" aria-label="'+(groups[key] || '')+label+'" data-key="'+key+'" data-style="'+field+'">'+
        pairs.map(([v,s]) => '<option value="'+v+'"'+(value===v ? ' selected' : '')+'>'+s+'</option>').join('')+'</select>';
    }
    function swatch(key,field,label) {
      return '<button class="topo-swatch" type="button" data-key="'+key+'" data-color="'+field+
        '" aria-label="'+(groups[key] || '')+label+'" aria-haspopup="dialog" aria-controls="topoColorPicker" aria-expanded="false"><i></i>▾</button>';
    }
    function cardSample(c,key) {
      const border = styles.css(styles.border(c,key==='chip'));
      return '<span class="topo-card-sample">'+
        '<svg aria-hidden="true" width="50" height="22"><rect x="1" y="1" width="48" height="20" fill="'+styles.css(c.fill)+
        '" stroke="'+border+'" stroke-width="'+(key==='chip' ? 2 : 1)+'" stroke-dasharray="'+(styles.dash(c).join(' ') || 'none')+'"/></svg>'+
        styles.marker(c,profile().size*.65)+'</span>';
    }
    function update() {
      profiles();
      for (const btn of pane.querySelectorAll('[data-color]')) {
        const {key,color} = btn.dataset, item = row(profile(),key);
        const value = color==='border' ? styles.border(item,key==='chip') : item[color];
        btn.querySelector('i').style.backgroundColor = styles.css(value);
        btn.title = btn.getAttribute('aria-label')+' · '+(styles.hex(item[color]) ? value :
          item[color]==='badge' ? '跟随角标' : '默认');
      }
      for (const cell of pane.querySelectorAll('[data-sample]')) {
        const key = cell.dataset.sample, item = row(profile(),key);
        cell.innerHTML = lines ? styles.sample(item,72) : cardSample(item,key);
      }
    }
    function change(key,field,value) {
      const draft = styles.editable(config);
      if (!draft) {
        showBanner('已保存 30 个配置，请先删除一个自定义配置。','warn');
        rerender();
        return;
      }
      row(draft, key)[field] = value;
      notifyChange();
      update();
    }
    function cells(key) {
      const fields = lines ? [swatch(key,'color','线条颜色'),choice(key,'pattern','线型',styles.patterns),
        choice(key,'width','线宽',styles.widths)] :
        [choice(key,'shape','角标形状',styles.markers),swatch(key,'badge','角标颜色'),swatch(key,'fill','填充颜色'),
          swatch(key,'border','边框颜色'),choice(key,'pattern','边框线型',styles.patterns)];
      return '<tr><td>'+groups[key]+'</td><td>'+fields.join('</td><td>')+'</td><td data-sample="'+key+'"></td></tr>';
    }
    const titles = lines ? ['通路','颜色','线型','线宽','预览'] :
      ['器件类型','角标','角标色','填充','边框','边框线型','预览'];
    pane.innerHTML =
      '<div class="topo-style-editor"><div class="topo-style-toolbar">颜色配置 <strong id="topoStyleName"></strong>'+
        '<button type="button" id="btnTopoStyleSaveAs" class="jlc-rules-btn jlc-rules-btn-secondary">另存为…</button></div>'+
      '<form id="topoProfileForm" hidden><label></label><input maxlength="32" class="jlc-rules-name-input" aria-label="配置名称">'+
        '<button class="jlc-rules-btn jlc-rules-btn-primary" type="submit">确定</button>'+
        '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary">取消</button><span role="alert"></span></form>'+
      '<div class="topo-style-scroll"><table class="jlc-rules-table"><thead><tr><th>'+titles.join('</th><th>')+
        '</th></tr></thead><tbody>'+Object.keys(groups).map(cells).join('')+'</tbody></table></div>'+
      (lines ? '' : '<div class="topo-style-toolbar">角标大小 '+choice('','size','角标大小',styles.sizes)+
        '选中边框 '+swatch('','selection','选中边框颜色')+'</div>')+
      '<div class="jlc-rules-note">'+(lines ? '线束和高亮支路沿用通路的颜色与线型，线宽自动加粗。底栏图例同步更新。' :
        '默认边框随主题变化，中心器件默认使用角标色。选中器件时优先显示选中边框。')+
        ' 编辑预设会自动创建副本。</div>'+
      '<div id="topoColorPicker" role="dialog" aria-modal="true" aria-label="选择颜色" tabindex="-1" hidden></div></div>';
    const editor = pane.querySelector('.topo-style-editor');
    const form = $('topoProfileForm'), name = form.querySelector('input'), error = form.querySelector('[role=alert]');
    function manage(action) {
      form.hidden = false;
      form.dataset.action = action;
      error.textContent = '';
      name.hidden = action==='delete';
      name.value = action==='rename' ? profile().name : '';
      form.querySelector('label').textContent = action==='delete' ? '删除「'+profile().name+'」？' :
        action==='rename' ? '重命名' : '另存为';
      if (!name.hidden) { name.focus(); name.select(); }
    }
    if (select) {
      select.onchange = () => {
        const action = select.value;
        select.value = String(config.active);
        if (/^-?\d+$/.test(action)) { config.active = Number(action); rerender(); }
        else manage(action);
      };
    }
    $('btnTopoStyleSaveAs').onclick = () => manage('save');
    /** @type {HTMLButtonElement} */ (form.querySelector('[type=button]')).onclick = () => { form.hidden = true; };
    form.onsubmit = ev => {
      ev.preventDefault();
      const value = name.value.trim(), action = form.dataset.action;
      if (action==='delete') {
        config.profiles.splice(config.active-1,1);
        config.active = 0;
      } else if (!value || [...styles.presets,...config.profiles].some(p => p.name===value && (action==='save' || p!==profile()))) {
        error.textContent = '请输入未使用的名称';
        return;
      } else if (action==='rename') profile().name = value;
      else if (!styles.copy(config,value)) { error.textContent = '最多保存 30 个配置'; return; }
      rerender();
    };
    for (const control of editor.querySelectorAll('[data-style]')) {
      control.onchange = () => {
        const {key,style} = control.dataset;
        change(key,style,['size','width'].includes(style) ? Number(control.value) : control.value);
      };
    }
    const picker = $('topoColorPicker');
    const palette = ['--series-1','--series-2','--series-3','--series-4','--series-5','--series-6',
      '--accent','--chart-cursor','--verdict-warn-fg','--text-primary','--text-muted','--border-control-hi',
      '--int-selected-bg','--verdict-waived-bg','--verdict-pass-bg','--verdict-warn-bg','--verdict-fail-bg','--bg-recessed'];
    function openPicker(btn) {
      const {key,color} = btn.dataset;
      const item = row(profile(),key);
      const theme = getComputedStyle(editor);
      const rgb = token => styles.hex(token) ? token : theme.getPropertyValue(token).trim();
      const value = rgb(color==='border' ? styles.border(item,key==='chip') : item[color]);
      const title = btn.getAttribute('aria-label');
      picker.innerHTML = '<strong>'+title+'</strong><div class="topo-palette">'+palette.map(rgb).filter(styles.hex).map(v =>
        '<button type="button" data-rgb="'+v+'" title="'+v+'" aria-label="'+v+'" style="background-color:'+v+'"></button>').join('')+
        '</div><form><input type="color" aria-label="自定义颜色" value="'+value+'">'+
        '<input type="text" aria-label="十六进制颜色" class="jlc-rules-cell-input" maxlength="7" value="'+value+'" required pattern="#?[a-fA-F0-9]{6}">'+
        '<button type="submit" class="jlc-rules-btn jlc-rules-btn-primary">确定</button></form>'+
        '<button type="button" data-reset-color>恢复默认</button>'+
        (color==='border' ? '<button type="button" data-follow>跟随角标</button>' : '');
      picker.hidden = false;
      btn.setAttribute('aria-expanded','true');
      const r = btn.getBoundingClientRect();
      picker.style.left = Math.max(4,Math.min(innerWidth-picker.offsetWidth-6,r.left))+'px';
      picker.style.top = Math.max(4,r.bottom+picker.offsetHeight+6>innerHeight ? r.top-picker.offsetHeight-2 : r.bottom+2)+'px';
      const apply = v => { change(key,color,v); closeTopologyColorPicker(); };
      const literal = /** @type {HTMLInputElement} */ (picker.querySelector('[type=text]')), native = /** @type {HTMLInputElement} */ (picker.querySelector('[type=color]'));
      native.oninput = () => { literal.value = native.value.toUpperCase(); };
      literal.oninput = () => {
        const v = '#'+literal.value.replace(/^#/,'');
        if (styles.hex(v)) native.value = v;
      };
      picker.querySelector('form').onsubmit = ev => { ev.preventDefault(); apply(native.value.toUpperCase()); };
      picker.onclick = ev => {
        const el = ev.target;
        if (!(el instanceof HTMLElement)) return;
        if (el.dataset.rgb) apply(el.dataset.rgb);
        if (el.hasAttribute('data-reset-color')) apply(row(styles.standard,key)[color]);
        if (el.hasAttribute('data-follow')) apply('badge');
      };
      literal.focus();
      literal.select();
    }
    for (const button of editor.querySelectorAll('[data-color]')) button.onclick = () => openPicker(button);
    update();
  }
