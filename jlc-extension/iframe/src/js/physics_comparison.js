  const PhysicsComparison = (() => {
    const esc = escapeHtml;
    const metrics = [
      ['max_drop_mv','最大压降 (mV)',3],
      ['peak_j_a_per_mm2','峰值电流密度 (A/mm²)',2],
      ['peak_temp_c','最高温度 (°C)',2],
      ['overloaded_vias_count','过孔过载 (个)',0],
    ];
    let dispose;
    function close() {
      dispose?.();
      dispose = null;
      $('stdExportTrial').hidden = true;
      $('stdExportTrial').onclick = null;
      $('stdComparison').hidden = true;
      $('stdComparison').replaceChildren();
    }

    // Only draw changes that can be matched to the original copper unambiguously.
    // The result's "patches" are new suggestions after solving, not the input.
    function geometry(result, patches, scene) {
      const ids = result.applied_patch_ids;
      if (!result.before || !result.after || !scene?.traces || !Array.isArray(ids) || result.skipped_patches?.length ||
          ids.length !== patches.length || !patches.length) return null;
      const original = [], changed = [], addedPours = [];
      for (const p of patches) {
        if (!ids.includes(p.patch_id) || (p.kind !== 'widen_trace' && p.kind !== 'shove_trace') || !p.routes_mm?.length ||
            ![p.x_mm,p.y_mm,p.current_width_mm,p.target_width_mm].every(Number.isFinite)) return null;
        for (const route of p.routes_mm) {
          const {original:seg,points,widths,chamfers} = route;
          if (seg?.length !== 5 || !widths?.length || points?.length !== widths.length + 1 ||
              !points.every(pt=>pt?.length === 2 && pt.every(Number.isFinite)) ||
              !widths.every(w=>Number.isFinite(w) && w > 0)) return null;
          const matches = scene.traces.filter(t=>t.net === p.net && t.layer === p.layer &&
            [t.x1,t.y1,t.x2,t.y2,t.w].every((v,i)=>Math.abs(v-seg[i]) < 0.002));
          if (matches.length !== 1 || original.includes(matches[0])) return null;
          original.push(matches[0]);
          widths.forEach((w,i)=>{
            const [x1,y1] = points[i], [x2,y2] = points[i+1];
            changed.push({...matches[0],x1,y1,x2,y2,w});
          });
          if (Array.isArray(chamfers)) {
            for (const ring of chamfers) {
              if (!Array.isArray(ring) || ring.length < 3) continue;
              const ext = ring.map(pt => [Number(pt[0]), Number(pt[1])]);
              if (ext.every(pt => pt.every(Number.isFinite))) {
                addedPours.push({ net: p.net, layer: p.layer, ext, holes: [] });
              }
            }
          }
        }
      }
      const replace = new Set(original);
      const after = {
        ...scene,
        traces: scene.traces.filter(t=>!replace.has(t)).concat(changed),
        pours: (Array.isArray(scene.pours) ? scene.pours : []).concat(addedPours),
      };
      return [{scene,segments:original},{scene:after,segments:changed}];
    }
    function rows(result) {
      return metrics.flatMap(([key,title,digits])=>{
        const a = result.before[key], b = result.after[key];
        if (![a,b].every(Number.isFinite)) return [];
        const delta = Number((b-a).toFixed(digits));
        const change = delta ? (delta > 0 ? '+' : '') + fmtNum(delta,digits) + (title.includes('°C') ? ' K' : '') : '无变化';
        return [{title,a:fmtNum(a,digits),b:fmtNum(b,digits),change,delta}];
      });
    }
    function table(result) {
      return '<table><thead><tr><th>指标</th><th>原始</th><th>试算后</th><th>变化</th></tr></thead><tbody>'+
        rows(result).map(r=>`<tr><td>${r.title}</td><td>${r.a}</td><td>${r.b}</td>`+
          `<td class="${r.delta>0?'compare-delta bad':r.delta<0?'compare-delta good':''}">${r.change}</td></tr>`).join('')+'</tbody></table>';
    }
    function widthChange(p) {
      return fmtNum(p.current_width_mm,3)+' → '+fmtNum(p.target_width_mm,3)+' mm';
    }
    function center(p) {
      return '('+fmtNum(p.x_mm,2)+', '+fmtNum(p.y_mm,2)+') mm';
    }
    // The post-write report recomputes the current board. A trial must instead
    // export exactly the two snapshots returned by the what-if request.
    function exportTrial(result,patches) {
      const list = patches.map(p=>'<li>'+[p.net,p.layer_display || p.layer,center(p),widthChange(p)]
        .map(esc).join(' · ')+'</li>').join('');
      const html = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>改板试算对比</title>'+
        '<style>body{font:14px/1.6 sans-serif;margin:2rem}table{border-collapse:collapse}td,th{padding:4px 14px;border:1px solid currentColor;text-align:left}</style>'+
        '<body><h1>改板试算对比</h1><p>本次试算未修改 PCB。</p><p>'+esc(result.board_name || '')+' · '+esc(result.net || patches[0].net)+'</p>'+table(result)+'<h2>试算采用的走线改动</h2><ul>'+list+'</ul></body></html>';
      downloadTextBlob(html,'eprjphys_what_if.html','text/html;charset=utf-8');
    }
    function results(body,result) {
      body.innerHTML = table(result);
    }
    function open(result,patches,pair,exitPreview) {
      const host = $('stdComparison'), side = $('stdSide');
      const layers = [...new Set(patches.map(p=>p.layer))];
      const label = p=>esc(p.layer_display || p.layer);
      const higher = rows(result).filter(r=>r.delta>0);
      const pct = result.delta?.max_drop_pct;
      const drop = Number.isFinite(pct) && pct < 0 ? '压降降低 '+fmtNum(-pct,1)+'%，' : '';
      const summary = higher.length ? '需复核 · '+drop+higher.map(r=>r.title+' '+r.change).join('，') :
        drop+'请核对各项变化';
      $('stdExportTrial').hidden = false;
      $('stdExportTrial').onclick = ()=>exportTrial(result,patches);
      host.hidden = false;
      host.innerHTML = '<div class="pane-head"><strong>'+summary+'</strong></div>'+
        '<div class="pane-head"><div class="tabs tabs-flush">'+layers.map((l,i)=>
          `<button type="button" class="tab" data-layer-index="${i}">${label(patches.find(p=>p.layer===l))}</button>`).join('')+
        '</div><label class="check-wrap"><input type="checkbox" checked data-link>联动缩放</label>'+
        '<button type="button" class="btn btn-xs" data-fit>定位改动</button></div>'+
        '<div class="std-pair">'+['A　原始走线','B　试算方案'].map(t=>
          `<div class="std-half"><div class="canvas-foot">${t}<span></span></div>`+
          `<div class="canvas-wrap"><canvas aria-label="${t}"></canvas></div></div>`).join('')+'</div>';
      side.innerHTML = EDS.InspectorSection('改板试算 · '+patches[0].net,
        '勾选要重新试算的改动。画布与指标显示上次试算结果。')+
        patches.map((p,i)=>EDS.InspectorSection('',
          `<label class="check-wrap"><input type="checkbox" data-pick="${i}" checked> ${i+1}　${label(p)} · ${p.routes_mm.length} 段</label>`+
          `<div class="overview-head-row">线宽　${widthChange(p)}</div>`+
          `<div class="overview-head-row">中心　${center(p)}<span class="spacer"></span>`+
          `<button type="button" class="btn btn-xs" data-focus="${i}">定位</button></div>`)).join('')+
        '<div class="eds-ins-section"><div class="eds-ins-actions"><button type="button" class="btn btn-xs btn-primary" data-retry>重新试算</button>'+
        '<button type="button" class="btn btn-xs" data-return>返回改板建议</button></div></div>';
      side.scrollTop = 0;
      const views = pair.map(({scene,segments},i)=>{
        const canvas = host.querySelectorAll('canvas')[i];
        const engine = PcbCanvasEngine.create();
        engine.setScene(scene);
        engine.setHighlights({copperNets:[patches[0].net],copperSegments:segments});
        return {canvas,engine};
      });
      const linked = host.querySelector('[data-link]');
      const draw = () => views.forEach(v=>v.engine.render(v.canvas,{theme:getCanvasThemeTokens()}));
      const unbind = views.map(({canvas,engine},i)=>engine.bindInteractions(canvas,{onCameraChange:()=>{
        if (linked.checked) Object.assign(views[1-i].engine.cam,engine.cam);
        draw();
      }}));
      let current = patches[0];
      function focus(p) {
        current = p;
        host.querySelectorAll('[data-layer-index]').forEach((b,i)=>b.classList.toggle('active',layers[i] === p.layer));
        views.forEach(({engine})=>engine.setActiveLayer(p.layer));
        draw();
        views.forEach(({engine},i)=>{
          host.querySelectorAll('.canvas-foot span')[i].textContent =
            '线宽 '+fmtNum(i ? p.target_width_mm : p.current_width_mm,3)+' mm';
          engine.focusPoint(p.x_mm,p.y_mm,9);
        });
        draw();
      }
      host.querySelectorAll('[data-layer-index]').forEach((b,i)=>b.onclick=()=>focus(patches.find(p=>p.layer===layers[i])));
      host.querySelector('[data-fit]').onclick = ()=>focus(current);
      side.querySelectorAll('[data-focus]').forEach((b,i)=>b.onclick=()=>focus(patches[i]));
      const picked = ()=>Array.from(side.querySelectorAll('[data-pick]:checked'),el=>patches[Number(el.dataset.pick)]);
      const retry = side.querySelector('[data-retry]');
      side.querySelectorAll('[data-pick]').forEach(el=>el.onchange=()=>{retry.disabled = !picked().length;});
      retry.onclick = ()=>{
        const subset = picked();
        if (state.whatIfRunning || !subset.length) return;
        exitPreview();
        openSelectedRepairs(subset,true);
      };
      side.querySelector('[data-return]').onclick = exitPreview;
      const observer = new ResizeObserver(()=>{ if (host.offsetWidth) focus(current); });
      observer.observe(host);
      unbind.push(Bus.on('pcb-ruler-unit', draw));
      dispose = ()=>{ observer.disconnect(); unbind.forEach(off=>off()); };
      focus(current);
    }
    return {geometry,open,close,results};
})();
