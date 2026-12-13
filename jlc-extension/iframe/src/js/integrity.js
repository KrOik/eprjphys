// Shared by the local bridge and the offline report. All values stay local.
  const IntegrityView = (() => {
    const esc = escapeHtml;
    const n = (v, d=2) => v == null ? '—' : Number(v).toFixed(d);
    const label = {PASS:'通过', FAIL:'未通过', INCOMPLETE:'输入不完整', DISCONNECTED:'断连', VRM_OUT_OF_REGULATION:'稳压失效'};
    const badge = s => EDS.VerdictBadge(s === 'PASS' ? 'pass' : s === 'INCOMPLETE' ? 'skipped' : 'fail', {label:label[s] || s});
    const metric = (key, value, unit, digits=2) => EDS.MetricAtom({label:key,value,unit,digits,compact:true,conditionsLabel:''});
    const panel = (title, html) => '<section class="pi-section"><h3>'+esc(title)+'</h3>'+html+'</section>';
    const table = (heads,rows) => '<table><thead><tr>'+heads.map(x=>'<th>'+esc(x)+'</th>').join('')+'</tr></thead><tbody>'+
      rows.map((cells,i)=>'<tr data-row="'+i+'">'+cells.map(x=>'<td>'+x+'</td>').join('')+'</tr>').join('')+'</tbody></table>';
    const select = (key, text, choices, value) => '<label>'+esc(text)+'<select data-pick="'+key+'">'+choices.map(([id,t])=>
      '<option value="'+esc(id)+'"'+(String(value)===String(id)?' selected':'')+'>'+esc(t)+'</option>').join('')+'</select></label>';
    const notify = action => window.EpTelemetry?.trackPrimaryAction('physics',action);
    function chart(x,lines,unit,logX=true,logY=false,index=null,xUnit='Hz',markers=[]) {
      return GndCharts.render({xValues:x,xScale:logX?'log':'linear',xFormat:logX?'freq':'num',xUnit,
        yScale:logY?'log':'linear',yUnit:unit,cursorIndex:index,interactiveFreq:true,
        width:560,height:226,markers,series:lines.map(([title,values],i)=>({id:'pi'+i,label:title,values}))});
    }
    function cursor(el,x,log,index,draw) {
      const fill = i => {
        el.querySelector('output').textContent = log ? GndCharts.fmtFreqShort(x[i])+'Hz' : n(x[i],5)+' µs';
        el.querySelector('input').value=i;
        el.querySelector('.pi-grid').innerHTML=draw(i);
      };
      const slider=el.querySelector('input');
      slider.max=x.length-1;
      slider.onchange=()=>notify('integrity_cursor');
      slider.oninput=()=>fill(Number(slider.value));
      el.onclick=e=>{
        const hit=e.target.closest('.eds-mc-hit');
        if (!hit) return;
        const r=hit.getBoundingClientRect();
        const target=x[0]+(x[x.length-1]-x[0])*(e.clientX-r.left)/r.width;
        const i=log ? GndCharts.clientXToFreqIndex(hit,e.clientX,x) : x.reduce((a,t,k)=>Math.abs(target-t)<Math.abs(target-x[a])?k:a,0);
        fill(i);
        notify('integrity_cursor');
      };
      fill(Math.min(index,x.length-1));
    }
    function cursorBox(id) {
      return '<div data-cursor="'+id+'" class="pi-stack"><div class="pi-bar"><span>同步游标</span><input aria-label="同步游标" type="range" min="0" step="1"><output></output></div><div class="pi-grid"></div></div>';
    }
    function paint(canvas,victim,noise,field,key,selected,onSelect) {
      const ctx=canvas.getContext('2d');
      const style=getComputedStyle(canvas);
      const color=k=>style.getPropertyValue(k).trim();
      const pos=color('--verdict-fail-fg'), neg=color('--info');
      const W=canvas.width,H=canvas.height;
      ctx.clearRect(0,0,W,H);
      if (field) {
        const data=field[key], max=Math.max(...data.flat())||1;
        data.forEach((row,j)=>row.forEach((v,i)=>{
          ctx.fillStyle=pos;
          ctx.globalAlpha=Math.sqrt(v/max);
          ctx.fillRect(i*W/row.length,(data.length-1-j)*H/data.length,W/row.length+1,H/data.length+1);
        }));
        ctx.globalAlpha=1;
        canvas.title='峰值 '+max.toPrecision(4)+(key==='e_v_m'?' V/m':' A/m');
      } else {
        const pts=victim.segments.flatMap(t=>[t.start,t.end]);
        const x=pts.map(p=>p[0]),y=pts.map(p=>p[1]);
        const cx=(Math.max(...x)+Math.min(...x))/2,cy=(Math.max(...y)+Math.min(...y))/2;
        const scale=Math.min((W-60)/Math.max(.01,Math.max(...x)-Math.min(...x)),(H-60)/Math.max(.01,Math.max(...y)-Math.min(...y)));
        const point=p=>[(p[0]-cx)*scale+W/2,(cy-p[1])*scale+H/2];
        const max=Math.max(...noise.segment_mv.map(Math.abs))||1;
        const paths=victim.segments.map((t,i)=>{
          const path=new Path2D();
          path.moveTo(...point(t.start)); path.lineTo(...point(t.end));
          ctx.strokeStyle=noise.segment_mv[i]<0?neg:pos;
          ctx.lineCap='round';ctx.lineWidth=i===selected?19:9;
          ctx.globalAlpha=.35+.65*Math.abs(noise.segment_mv[i])/max;
          ctx.stroke(path);
          return path;
        });
        ctx.globalAlpha=1;
        canvas.onclick=e=>{
          const r=canvas.getBoundingClientRect();
          ctx.lineWidth=30;
          const i=paths.findIndex(p=>ctx.isPointInStroke(p,(e.clientX-r.left)*W/r.width,(e.clientY-r.top)*H/r.height));
          if (i>=0) { onSelect(i,false); notify('integrity_canvas'); }
        };
        canvas.ondblclick=()=>onSelect(selected,true);
      }
      if (window.EpWatermark) window.EpWatermark.applyToCanvas(canvas);
      else if (window.__epStampCanvas) window.__epStampCanvas(canvas);
      else window.addEventListener('load',()=>window.__epStampCanvas?.(canvas),{once:true});
    }
    function mount(root,data,locate) {
      const ui={probe:0,source:0,victim:0,state:'high',bw:data.bandwidth,field:'e_v_m',segment:0};
      const render=()=>{
        const p=data.profiles[ui.probe],b=data.budgets[ui.probe]?.[ui.bw],dc=data.dc;
        const sources=data.noise?.sources||[],source=sources[ui.source],victim=source?.victims[ui.victim];
        const wave=victim?.[ui.state][ui.bw],t=p?.transient;
        const tools=[
          data.profiles.length?select('probe','负载',data.profiles.map((q,i)=>[i,q.net+' · '+q.refdes]),ui.probe):'',
          select('bw','带宽',[['full','全带宽'],['scope','20 MHz']],ui.bw),
          sources.length?select('source','开关节点',sources.map((q,i)=>[i,q.net]),ui.source):'',
          victim?select('victim','接收网络',source.victims.map((q,i)=>[i,q.net]),ui.victim):'',
          victim?select('state','保持状态',[['high','高电平'],['low','低电平']],ui.state):'',
          source?select('field','近场',[['e_v_m','电场 E'],['h_a_m','磁场 H']],ui.field):'',
        ];
        const verdict=b?.status || (data.action==='crosstalk' && wave && !data.noise.preview && victim.connected && data.status!=='INCOMPLETE' ?
          (wave.margin_pct>=0?'PASS':'FAIL') : p?.status||data.status);
        const sections=['<div class="pi-bar">'+badge(verdict)+tools.join('')+'</div>'];
        if (data.warnings.length) sections.push('<div class="pi-notes">'+data.warnings.map(esc).join('<br>')+'</div>');
        const nums=[];
        if(p) nums.push(metric('最小阻抗裕量',p.margin_db,'dB'),metric('最差频点',p.worst_hz==null?null:p.worst_hz/1e6,'MHz',3));
        if(t) nums.push(metric('阶跃跌落',t[ui.bw].undershoot_mv,'mV'),metric('释放过冲',t[ui.bw].overshoot_mv,'mV'));
        if(b) nums.push(metric('纹波合成',b.ripple_rss_mv,'mV'),metric('最小容差裕量',b.worst_margin_mv,'mV'));
        if(wave) nums.push(metric('接收峰值',wave.peak_mv,'mV'),metric('逻辑裕量',wave.margin_pct,'%'),metric('热回路电感',source.source.loop_nh,'nH'));
        if(nums.length) sections.push('<div class="pi-nums">'+nums.join('')+'</div>');
        if(b) sections.push(panel('双侧电压容差 · mV',table(['分项','下侧偏差','上侧偏差','下限预算','上限预算','下侧裕量','上侧裕量','判定'],
          b.rows.map(r=>[({dc:'直流',ac:'交流',total:'合计'})[r.kind],...[r.used_mv,r.limit_mv,r.margin_mv].flatMap(v=>[n(v?.[0]),n(v?.[1])]),badge(r.status)]))));
        if(p) sections.push(cursorBox('freq'));
        if(t) sections.push(cursorBox('time'));
        if(p?.capacitors.length) sections.push(panel('逐颗电容降额',table(['位号','偏压 V','温度 °C','有效容值 µF','自谐振 MHz','额定范围'],
          p.capacitors.map(c=>[esc(c.refdes),n(c.voltage_v),n(c.temperature_c),n(c.effective_f*1e6,4),n(c.srf_hz*1e-6,3),c.outside_rating?'超出':'范围内']))));
        if(dc) {
          sections.push(panel('负载引脚',table(['引脚','网络','电流 A','电压 V','跌落 mV','抬升 mV','判定'],dc.loads.map(r=>
            [esc(r.pin||r.refdes),esc(r.net),n(r.current_a,3),n(r.voltage_v,5),n(r.drop_mv),n(r.boost_mv),badge(r.status)]))));
          if(dc.regulators.length) sections.push(panel('稳压器与相间均流',table(['器件','输出网络','输入 V','输入 A','各相电流 A','相差 mV','损耗 W','稳压状态'],
            dc.regulators.map(r=>[esc(r.refdes),esc(r.net),n(r.input_voltage_v,4),n(r.input_current_a,4),r.phase_currents_a.map(v=>n(v,4)).join(' / '),n(r.imbalance_mv),n(r.loss_w,4),badge(r.status)]))));
          if(dc.thermal) sections.push(panel('热平衡', '<div class="pi-nums">'+metric('峰值温度',dc.thermal.peak_c,'°C')+metric('热平衡误差',dc.thermal.heat_balance_error_w,'W',6)+dc.thermal.clamp_heat_w.map((v,i)=>metric('夹持边 '+(i+1),v,'W',4)).join('')+'</div>'));
        }
        if(source) {
          if(wave) sections.push('<div class="pi-grid">'+cursorBox('noise')+cursorBox('pulse')+'</div>');
          const details=wave?panel('峰值归因 · 红正蓝负','<canvas class="pi-path" width="800" height="240"></canvas><div class="pi-segments">'+
              table(['段号','层','起点 mm','终点 mm','贡献 mV'],victim.segments.map((v,i)=>[i+1,esc(v.layer),v.start.map(x=>n(x)).join(', '),v.end.map(x=>n(x)).join(', '),n(wave.segment_mv[i],5)]))+'</div>'):'';
          const units=ui.field==='e_v_m'?' V/m':' A/m';
          sections.push('<div class="pi-grid">'+details+panel('近场切片 · '+n(source.field.height_mm)+' mm · '+GndCharts.fmtFreqShort(source.field_hz)+'Hz',
            '<canvas class="pi-field" width="640" height="480"></canvas><div class="pi-hint">0 — '+Math.max(...source.field[ui.field].flat()).toPrecision(4)+units+' · X '+n(source.field.x_mm[0])+' … '+n(source.field.x_mm.at(-1))+' mm · Y '+n(source.field.y_mm[0])+' … '+n(source.field.y_mm.at(-1))+' mm</div>')+'</div>');
        }
        root.innerHTML=sections.join('');
        root.querySelectorAll('[data-pick]').forEach(sel=>sel.onchange=()=>{
          const k=sel.dataset.pick;
          ui[k]=sel.value;
          if(k==='source') ui.victim=0;
          ui.segment=0;
          notify('integrity_'+k);
          render();
        });
        const box=key=>root.querySelector('[data-cursor="'+key+'"]');
        if(p) {
          const f=p.frequency_hz;
          const lines=[['|Z|',p.z_ohm]];
          if(p.mask_ohm) lines.push(['目标',p.mask_ohm]);
          p.capacitors.forEach(c=>lines.push([c.refdes,c.impedance_ohm]));
          const bw=f.findIndex(v=>v>=p.bandwidth_hz);
          cursor(box('freq'),f,true,Math.max(0,f.indexOf(p.worst_hz)),i=>
            panel(p.die_probe?'芯片内部阻抗':'焊盘驱动点阻抗',chart(f,lines,'Ω',true,true,i,'Hz',bw>=0?[{xIndex:bw,label:'环路带宽'}]:[]))+
            panel('电阻与电抗',chart(f,[['R',p.resistance_ohm],['X',p.reactance_ohm]],'Ω',true,false,i)));
        }
        if(t) cursor(box('time'),t.time_us,false,t[ui.bw].voltage_mv.indexOf(Math.min(...t[ui.bw].voltage_mv)),i=>
          panel('负载阶跃',chart(t.time_us,[['电流',t.current_a]],'A',false,false,i,'µs'))+
          panel('闭环电压偏移',chart(t.time_us,[[ui.bw==='scope'?'20 MHz':'全带宽',t[ui.bw].voltage_mv]],'mV',false,false,i,'µs')));
        if(source) paint(root.querySelector('.pi-field'),null,null,source.field,ui.field);
        if(wave) {
          const titles=['容性','感性','共享地','合计'];
          const ts=wave.waves_mv[0].map((_,j)=>1e6*j/source.frequency_hz[0]/wave.waves_mv[0].length);
          const curves=y=>y.map((values,j)=>[titles[j],values]);
          cursor(box('noise'),source.frequency_hz,true,0,i=>panel('接收端谐波',chart(source.frequency_hz,curves(wave.spectrum_mv),'mV',true,false,i)));
          cursor(box('pulse'),ts,false,wave.peak_index,i=>panel('接收端噪声',chart(ts,curves(wave.waves_mv),'mV',false,false,i,'µs')));
          const rows=root.querySelectorAll('.pi-segments [data-row]');
          const choose=(i,jump)=>{
            ui.segment=i;
            rows.forEach((row,j)=>row.setAttribute('aria-selected',String(i===j)));
            const v=victim.segments[i];
            if(jump && locate) locate({net:victim.net,layer:v.layer,x_mm:(v.start[0]+v.end[0])/2,y_mm:(v.start[1]+v.end[1])/2});
            paint(root.querySelector('.pi-path'),victim,wave,null,null,i,choose);
          };
          rows.forEach((row,j)=>{
            row.onclick=()=>{choose(j,false); notify('integrity_segment');};
            row.ondblclick=()=>choose(j,true);
          });
          choose(ui.segment,false);
        }
      };
      render();
      return render;
    }
    return {mount};
  })();
