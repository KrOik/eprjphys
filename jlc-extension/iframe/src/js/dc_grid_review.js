  // A read-only review has its own lifecycle and never replaces the main analysis.
  (() => {
    const dialog=$('dcGridDialog');
    if (!dialog) return;
    const output=$('dcGridResults'), verdict=$('dcGridVerdict');
    const labels={stable:'所列观测量稳定',unstable:'未收敛',unknown:'未知',incomparable:'工况不可比',
      failed:'求解或数值检查失败',oscillating:'方向反复',growing:'差异增大',outside:'超差',drifting:'整体漂移'};
    const names={max_ir_drop_mv:'最大压降',sink_avg_ir_drop_mv:'负载平均压降',
      joule_power_w:'焦耳损耗',peak_current_density_a_per_mm2:'峰值电流密度'};
    const fmt=v=>Number.isFinite(v)?String(Number(v.toPrecision(5))):'—';
    let controller=null, watch=null, snapshot='';
    function clear(text='') {
      controller?.abort();
      controller=null;
      $('dcGridRun').disabled=false;
      output.replaceChildren();
      verdict.dataset.status='';
      verdict.textContent=text;
    }
    function conditions() {
      const net=$('railSelect').value;
      const current=Number($('inputCurrent').value || 1);
      const adv=getPhysicsAdvSolverOptions();
      const ports=getActiveBoundaryOverrides(net,current);
      return {board_token:state.boardToken,net,current_a:current,voltage_v:Number($('inputVoltage').value),
        ambient_temp_c:adv.ambient_temp_c ?? 25,port_radius_mm:adv.port_radius_mm ?? undefined,
        source_refs:ports.source_refs,sink_refs:ports.sink_refs,
        sink_currents:ports.sink_currents,sink_weights:ports.sink_weights};
    }
    function sameBoard() {
      return !state.boardDirty && snapshot===JSON.stringify(conditions());
    }
    function table(headings,rows) {
      const wrap=document.createElement('section'), grid=document.createElement('table');
      const header=grid.createTHead().insertRow();
      for (const title of headings) {
        const th=document.createElement('th');
        th.textContent=title;
        header.append(th);
      }
      const body=grid.createTBody();
      for (const values of rows) {
        const tr=body.insertRow();
        for (const value of values) {
          const cell=tr.insertCell();
          cell.textContent=String(value);
          if (String(value).includes('超差')) cell.className='grid-alert';
        }
      }
      wrap.append(grid);
      output.append(wrap);
    }
    function note(text) {
      const p=document.createElement('p');
      p.textContent=text;
      output.append(p);
    }
    function validateScope(g,req,applied) {
      const pins=g.source_pins, loads=g.load_pins_a, budget=g.max_grid_cells;
      const owns=(ref,k)=>k===ref || k.startsWith(ref+'.');
      const matches=(refs,keys)=>!refs?.length || (refs.every(ref=>keys.some(k=>owns(ref,k))) &&
        keys.every(k=>refs.some(ref=>owns(ref,k))));
      const settingsMatch=(want,got)=>want==null || (got!=null && Object.keys(want).length===Object.keys(got).length &&
        Object.entries(want).every(([k,v])=>Object.hasOwn(got,k) && got[k]===v));
      if (!Array.isArray(pins) || !pins.length || !loads || !Object.keys(loads).length ||
          !matches(req.source_refs,pins) || !matches(req.sink_refs,Object.keys(loads)) ||
          !settingsMatch(req.sink_currents,applied?.sink_currents) || !settingsMatch(req.sink_weights,applied?.sink_weights) ||
          Object.entries(req.sink_currents || {}).some(([key,amp])=>Object.hasOwn(loads,key) &&
            Math.abs(loads[key]-amp)>Math.max(1e-12,Math.abs(amp)*1e-9)) ||
          !Object.values(loads).every(v=>Number.isFinite(v) && v>=0) || !Number.isFinite(g.total_current_a) ||
          Math.abs(Object.values(loads).reduce((a,b)=>a+b,0)-g.total_current_a)>Math.max(1e-12,1e-9*g.total_current_a) ||
          g.relative_tolerance!==req.grid_review.relative_tolerance ||
          !Number.isInteger(budget) || budget<1 || budget>req.grid_review.max_grid_cells) {
        throw new Error('结果与所选端口、负载、容差或单元上限不符。');
      }
    }
    function hasStableEvidence(g) {
      const rows=g.levels, ms=g.metrics;
      if (!ms || !Array.isArray(g.vias) || !g.vias.every(v=>v.connected===true) ||
          !Number.isFinite(g.residual_limit) || g.residual_limit<=0 || g.residual_limit>1e-8) return false;
      const required=[...Object.keys(names),...Object.keys(g.load_pins_a).map(k=>'port/'+k),
        ...g.vias.flatMap((v,i)=>['via/'+i,...(v.segments?.length>1?v.segments.map((_,j)=>'via/'+i+'/segment/'+j):[])])];
      if (required.some(k=>!Object.hasOwn(ms,k))) return false;
      if (rows.some((r,i)=>!Number.isInteger(r.grid_cells) || r.grid_cells<1 || r.grid_cells>g.max_grid_cells ||
          (i>0 && r.grid_cells!==4*rows[i-1].grid_cells) || !Number.isFinite(r.residual) ||
          r.residual<0 || r.residual>g.residual_limit || r.balance?.passed!==true ||
          ['port_imbalance_a','max_node_imbalance_a','work_error_w','power_map_error_w'].some(k=>!Number.isFinite(r.balance?.[k])))) return false;
      return Object.entries(ms).every(([k,m])=>{
        const vs=rows.map(r=>r.values?.[k]);
        if (!m || m.status!=='stable' || !vs.every(Number.isFinite) ||
            !Number.isFinite(m.absolute_tolerance) || m.absolute_tolerance<0) return false;
        const lo=Math.min(...vs), hi=Math.max(...vs), span=m.span;
        const limit=Math.max(m.absolute_tolerance,g.relative_tolerance*Math.max(Math.abs(lo),Math.abs(hi)));
        return span?.within===true && span.minimum===lo && span.maximum===hi && hi-lo<=limit &&
          rows.slice(1).every((r,n)=>Number.isFinite(r.differences?.[k]?.delta) &&
            (n<rows.length-3 || r.differences[k].within===true));
      });
    }
    function show(data,req) {
      const g=data?.grid_review;
      if (!data?.ok || data.mode!=='dc_grid_review' || data.board_token!==req.board_token ||
          data.net!==req.net || !g || !Array.isArray(g.levels) || !['stable','unstable','unknown','incomparable','failed'].includes(g.status)) {
        throw new Error('报告缺失或工况不符，请核对配套引擎并重试。');
      }
      validateScope(g,req,data.conditions);
      const rows=g.levels;
      if (g.net!==req.net || g.reference_voltage_v!==req.voltage_v ||
          Math.abs(g.total_current_a-req.current_a)>1e-9 || g.temp_c!==req.ambient_temp_c ||
          g.requested_levels!==req.grid_review.levels || rows.some((r,i)=>r.dx_mm!==req.dx_mm/2**i)) {
        throw new Error('返回的端口工况或网格与请求不符，请重新复核。');
      }
      if (g.status==='stable' && (rows.length!==g.requested_levels || !hasStableEvidence(g))) {
        throw new Error('稳定判定缺少逐档证据，请重新计算。');
      }
      note('供电 '+g.source_pins.join('、')+' → 负载 '+Object.entries(g.load_pins_a)
        .map(([k,v])=>k+' '+fmt(v)+' A').join('、')+' · 单档实际预算 '+g.max_grid_cells+' 单元');
      if (rows.length) {
        note('数值检查 · 线性残差上限 '+fmt(g.residual_limit)+'，守恒独立核算');
        table(['步长 mm','单元 / 活跃','孤岛','线性残差','守恒','端口差 A','最大节点差 A','功差 W','热图差 W','耗时 ms'],
          rows.map(r=>[fmt(r.dx_mm),r.grid_cells+' / '+r.active_cells,r.islands,fmt(r.residual),
            !r.balance?'未知':r.balance.passed?'通过':'失败',fmt(r.balance?.port_imbalance_a),
            fmt(r.balance?.max_node_imbalance_a),fmt(r.balance?.work_error_w),fmt(r.balance?.power_map_error_w),fmt(r.elapsed_ms)]));
        note('相邻变化和全档跨度均按同一容差比较。峰值只表示网格采样的最大值，不是全场误差或实测精度。');
        table(['观测量','判定','绝对容差','全档跨度 / 容许值',...rows.map(r=>fmt(r.dx_mm)+' mm')],
          Object.entries(g.metrics).map(([key,m])=>{
            const parts=key.split('/'), via=parts[0]==='via'?g.vias[Number(parts[1])]:null;
            const seg=via && parts[2]==='segment'?via.segments?.[Number(parts[3])]:null;
            const title=via?'过孔 '+(via.id || key)+(seg?' '+seg.join('→'):'')+' ('+fmt(via.x_mm)+', '+fmt(via.y_mm)+') mm':
              names[key] || key.replace('port/','压降 ');
            return [title+' · '+m.unit,labels[m.status],fmt(m.absolute_tolerance),m.span?fmt(m.span.delta)+' / '+fmt(m.span.limit):'—',...rows.map(r=>{
              const d=r.differences[key];
              return fmt(r.values[key])+(d?'  Δ '+fmt(d.delta)+' / '+(d.relative==null?'—':fmt(d.relative*100)+'%')+(d.within?'':' 超差'):'');
            })];
          }));
      }
      verdict.dataset.status=g.status;
      verdict.textContent=labels[g.status]+' · '+rows.length+'/'+g.requested_levels+' 档 · '+
        fmt(g.elapsed_ms)+' ms · '+(g.stop_dx_mm?fmt(g.stop_dx_mm)+' mm · ':'')+g.reason;
    }
    $('dcGridOpen').onclick=()=>{
      clear();
      const req=conditions();
      snapshot=JSON.stringify(req);
      $('dcGridPitch').value=$('dxSelect').value;
      $('dcGridScope').textContent=(req.net || '未选网络')+' · '+fmt(req.voltage_v)+' V · '+
        fmt(req.current_a)+' A'+($('inputCurrent').value?' 试算':' 负载压降试算')+' · 恒温 '+fmt(req.ambient_temp_c)+' °C';
      dialog.showModal();
      if (!req.board_token || !req.net || !sameBoard()) clear('请关闭并同步板卡，选择电源网络。');
      clearInterval(watch);
      watch=setInterval(()=>{
        if (!sameBoard()) {
          clearInterval(watch);
          clear('板卡或工况已变化，请关闭后重新复核。');
          $('dcGridRun').disabled=true;
        }
      },400);
    };
    $('dcGridClose').onclick=()=>dialog.close();
    dialog.onclose=()=>{ clearInterval(watch); clear(); };
    $('dcGridForm').oninput=()=>clear('参数已修改，请重新复核。');
    $('dcGridForm').onsubmit=async ev=>{
      ev.preventDefault();
      clear();
      const req={...conditions(),dx_mm:$('dcGridPitch').valueAsNumber,grid_review:{
        levels:$('dcGridLevels').valueAsNumber,max_grid_cells:$('dcGridCap').valueAsNumber,
        relative_tolerance:$('dcGridTol').valueAsNumber/100}};
      if (!sameBoard() || !req.board_token || !req.net) return clear('板卡不可用，请关闭并同步。');
      if (req.port_radius_mm!=null) return clear('仅支持原焊盘，请关闭并清空端口等效半径。');
      const task=new AbortController();
      controller=task;
      $('dcGridRun').disabled=true;
      verdict.textContent='逐档计算中… 关闭会丢弃结果，后台求解可能继续。';
      try {
        const data=await bridgeRequest('/api/v1/study/dc-via/preview','POST',req,
          {signal:task.signal,timeoutMs:300000});
        if (controller===task && sameBoard()) show(data,req);
      } catch (err) {
        if (controller===task) clear(err.user_message || err.message || '复核失败，请重试。');
      } finally {
        if (controller===task) { controller=null; $('dcGridRun').disabled=false; }
      }
    };
  })();
