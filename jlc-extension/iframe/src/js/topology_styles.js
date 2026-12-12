  // The built-in profile always resolves through the current light/dark theme.
  // Only explicit overrides use RGB. Never interpolate imported CSS into a swatch.
  const TopologyStyles = (() => {
    const types = {chip:'主控 / 逻辑',io:'连接器',link:'接口芯片',supply:'供电',clock:'时钟源',storage:'存储',discrete:'其他外设'};
    const domains = {power:'电源',data:'数据',clock:'时钟'};
    const markers = {triangle:'斜角',square:'方形',dot:'圆点',none:'无'};
    const patterns = {solid:'实线',dashed:'虚线',dotted:'点线',dashdot:'点划线'};
    const dashes = {solid:[],dashed:[8,4],dotted:[2,3],dashdot:[8,3,2,3]};
    const sizes = [10,14,18], widths = [1,1.25,1.5,2,2.5,3,4];
    const badges = {chip:'--series-5',io:'--series-1',link:'--series-2',supply:'--series-4',
      clock:'--series-3',storage:'--series-6',discrete:'--text-muted'};
    const paths = {power:['--series-4','solid'],data:['--series-1','dashed'],clock:['--series-3','dotted']};
    const hex = value => typeof value==='string' && /^#[0-9a-f]{6}$/i.test(value);
    const paint = (value,fallback) => hex(value) ? value.toUpperCase() : fallback;
    const option = (choices,value,fallback) => Object.keys(choices).includes(value) ? value : fallback;
    function profile(raw,name) {
      const cards = {}, lines = {};
      for (const key in types) {
        const c = raw?.cards?.[key];
        cards[key] = {shape:option(markers,c?.shape,'triangle'),badge:paint(c?.badge,badges[key]),
          fill:paint(c?.fill,'--bg-recessed'),border:c?.border==='badge' ? 'badge' : paint(c?.border,'auto'),
          pattern:option(patterns,c?.pattern,'solid')};
      }
      for (const key in domains) {
        const line = raw?.lines?.[key], [color,pattern] = paths[key];
        lines[key] = {color:paint(line?.color,color),pattern:option(patterns,line?.pattern,pattern),
          width:widths.includes(line?.width) ? line.width : 1.25};
      }
      return {name,cards,lines,size:sizes.includes(raw?.size) ? raw.size : 14,selection:paint(raw?.selection,'--accent-fg')};
    }
    const standard = profile(null,'默认样式');
    const outlined = profile(null,'分类边框');
    for (const card of Object.values(outlined.cards)) card.border = 'badge';
    const bold = profile(null,'加粗显示');
    bold.size = 18;
    for (const line of Object.values(bold.lines)) line.width = 2.5;
    const presets = [standard,outlined,bold];
    // Positive indices identify user profiles. Presets cannot be overwritten.
    function normalize(raw) {
      const profiles = [], names = new Set(presets.map(p => p.name));
      let active = Number.isInteger(raw?.active) && raw.active<0 && presets[-raw.active] ? raw.active : 0;
      if (Array.isArray(raw?.profiles)) raw.profiles.slice(0,30).forEach((p,i) => {
        const name = typeof p?.name==='string' ? p.name.trim().slice(0,32) : '';
        if (!name || names.has(name)) return;
        profiles.push(profile(p,name));
        names.add(name);
        if (i+1===raw.active) active = profiles.length;
      });
      return {active,profiles};
    }
    const selected = config => config.profiles[config.active-1] || presets[-config.active] || standard;
    function copy(config,name) {
      if (config.profiles.length>=30 || !name || [...presets,...config.profiles].some(p => p.name===name)) return false;
      config.active = config.profiles.push(profile(selected(config),name));
      return true;
    }
    function editable(config) {
      if (config.active<=0) {
        let i=1;
        while (i<=30 && !copy(config,i===1 ? '自定义' : '自定义 '+i)) i++;
      }
      return config.active>0 ? selected(config) : null;
    }
    const border = (card,hub) => card.border==='auto' ? (hub ? card.badge : '--border-control-hi') :
      card.border==='badge' ? card.badge : card.border;
    const css = value => value.startsWith('--') ? 'var('+value+')' : value;
    // Prefer the higher contrast text colour for a user-defined card fill.
    function contrast(fill) {
      const [r,g,b] = [1,3,5].map(i => {
        const v = parseInt(fill.slice(i,i+2),16)/255;
        return v<=.04045 ? v/12.92 : ((v+.055)/1.055)**2.4;
      });
      return .2126*r+.7152*g+.0722*b>.179 ? 'black' : 'white';
    }
    const dash = item => dashes[item.pattern];
    function sample(line,width) {
      return '<svg aria-hidden="true" width="'+width+'" height="12" viewBox="0 0 '+width+' 12">'+
        '<path d="M0 6H'+width+'" stroke="'+css(line.color)+'" stroke-width="'+line.width+
        '" stroke-dasharray="'+(dash(line).join(' ') || 'none')+'"/></svg>';
    }
    function marker(card,size) {
      if (card.shape==='none') return '';
      const path = card.shape==='dot' ? '<circle cx="5" cy="5" r="5"/>' :
        '<path d="'+(card.shape==='square' ? 'M0 0H10V10H0Z' : 'M10 0V10H0Z')+'"/>';
      return '<svg aria-hidden="true" width="'+size+'" height="'+size+'" viewBox="0 0 10 10" fill="'+css(card.badge)+'">'+path+'</svg>';
    }
    let current = standard;
    function preview(config) {
      current = selected(config);
      Bus.emit('topology:style',current);
    }
    return {types,domains,markers,patterns,sizes,widths,hex,normalize,standard,presets,selected,copy,editable,
      border,css,contrast,dash,sample,marker,preview,get current() { return current; }};
  })();
