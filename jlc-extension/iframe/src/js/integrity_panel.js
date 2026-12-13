(() => {
    const titles={zprofile:'阻抗与阶跃',crosstalk:'开关串扰',margins:'电压容差'};
    const sourceFields = new Set(['topology','vin_v','vout_v','current_a','frequency_hz','rise_ns','fall_ns','phases','qrr_nc','dead_ns','loop_nh']);
    const noiseFields = new Set([...sourceFields,'switch_net','scan_radius_mm','field_height_mm','victim_net','family','high_margin_mv','low_margin_mv']);
    let dialog, token, serial=0, last, active;
    function open(action) {
      if (!state.boardToken) { showBanner('请先在物理工作空间同步 PCB。','warn'); return; }
      if (!dialog) {
        dialog=document.createElement('dialog');
        dialog.className='pi-study pi-dialog';
        dialog.innerHTML='<header><strong>电源完整性</strong>'+
          Object.entries(titles).map(([id,t])=>'<button type="button" data-analysis="'+id+'">'+t+'</button>').join('')+
          '<button type="button" data-close>关闭</button></header>'+
          '<form class="pi-bar pi-controls">'+
          '<div class="pi-auto-banner" data-auto-banner hidden></div>'+
          [['net','电源网络'],['load_ref','负载位号'],['step_a','阶跃 A'],['slew_a_per_us','斜率 A/µs'],['loop_bandwidth_hz','环路带宽 Hz'],
           ['total_tolerance','总容差 mV'],['dc_tolerance','直流容差 mV'],['ac_tolerance','交流容差 mV'],
           ['dc_accuracy_pct_or_v','稳压精度 V 或 %'],['ripple_mv','纹波峰值 mV'],['load_line_ohm','负载线 Ω'],['dx_mm','网格 mm'],
           ['switch_net','开关网络'],['vin_v','输入电压 V'],['vout_v','输出电压 V'],['current_a','输出电流 A'],['frequency_hz','开关频率 Hz'],['phases','相数'],
           ['rise_ns','上升沿 ns'],['fall_ns','下降沿 ns'],['qrr_nc','恢复电荷 nC'],['dead_ns','死区 ns'],['loop_nh','回路电感 nH'],
           ['scan_radius_mm','搜索半径 mm'],['field_height_mm','切片高度 mm'],['victim_net','接收网络'],['high_margin_mv','高态容限 mV'],['low_margin_mv','低态容限 mV']].map(([k,t])=>
             '<label>'+t+'<input placeholder="使用配置" name="'+k+'" '+(/net|ref|accuracy|ripple/.test(k)?'':'type="number" min="0" step="any"')+'></label>').join('')+
          '<label>开关拓扑<select name="topology"><option value="">使用配置</option><option value="buck">Buck</option><option value="boost">Boost</option></select></label>'+
          '<label>接收端<select name="family"><option value="">使用配置</option><option value="cmos">CMOS</option><option value="open_drain">开漏</option><option value="series">串联端接</option><option value="parallel">并联端接</option><option value="lvds">LVDS</option><option value="analog">模拟高阻</option><option value="undriven">无驱动</option></select></label>'+
          '<label>直流网格<select name="mesh_backend"><option value="">使用配置</option><option value="fvm_cartesian">笛卡尔</option><option value="tri_p1">三角形</option></select></label>'+
          '<button type="submit" class="pi-run">计算</button><button type="button" data-save>保存配置到意图</button>'+
          '<button type="button" data-import>导入功率树与模型</button><input type="file" multiple hidden data-model-files>'+
          '<button type="button" data-export disabled>导出结果</button>'+
          '<details><summary>开关源、功率树、模型与掩模设置</summary><p>功率树和器件模型放在 intent 内。上方开关参数覆盖第一路开关源，接收端参数需要填写接收网络。多个纹波峰值用英文逗号分隔。留空沿用当前工程。</p><textarea aria-label="分析参数 JSON" name="advanced" rows="8" spellcheck="false"></textarea></details>'+
          '</form><div class="pi-main pi-stack"></div>';
        document.body.appendChild(dialog);
        const form=dialog.querySelector('form'), main=dialog.querySelector('.pi-main');
        const download=dialog.querySelector('[data-export]');
        const config=()=>{
          const cfg=JSON.parse(form.elements.advanced.value||'{}');
          if (!cfg || Array.isArray(cfg) || typeof cfg!=='object') throw Error('分析参数需要 JSON 对象。');
          const src={}, receiver={};
          for(const input of form.elements) if(input.name && input.name!=='advanced' && input.value.trim()) {
            const key=input.name;
            const value=input.type==='number'?Number(input.value):input.value.trim();
            if (sourceFields.has(key)) src[key]=value;
            else if (['family','high_margin_mv','low_margin_mv'].includes(key)) receiver[key]=value;
            else if (key==='ripple_mv') {
              const peaks=value.split(/[,，]/).map(v=>v.trim()?Number(v):NaN);
              if(peaks.some(x=>!Number.isFinite(x)||x<0)) throw Error('纹波峰值需要非负数。');
              cfg.ripple_mv=peaks;
            } else if(key!=='victim_net') cfg[key]=value;
          }
          if(Object.keys(src).length || (cfg.switch_net && cfg.switchers?.length)) {
            cfg.switchers=cfg.switchers||[];
            const first=cfg.switchers[0]||{};
            const net=cfg.switch_net||first.net;
            if(!net) throw Error('请指定开关网络。');
            cfg.switchers[0]={...first,...src,net};
          }
          const victim=form.elements.victim_net.value.trim();
          if(victim) {
            cfg.victims=[victim];
            cfg.receivers=cfg.receivers||{};
            cfg.receivers[victim]={...cfg.receivers[victim],...receiver};
          } else if(Object.keys(receiver).length) throw Error('请指定接收网络。');
          return cfg;
        };
        const invalidate=()=>{
          serial++;last=null;download.disabled=true;
          form.querySelector('.pi-run').disabled=false;
          main.textContent='设置已更新，点击计算查看结果。';
        };
        form.oninput=invalidate;
        const picker=form.querySelector('[data-model-files]');
        form.querySelector('[data-import]').onclick=()=>picker.click();
        picker.onchange=async()=>{
          if(!picker.files.length || token!==state.boardToken) return;
          const id=++serial;
          try {
            const cfg=JSON.parse(form.elements.advanced.value||'{}');
            const input=Array.from(picker.files);
            if(input.length>128||input.reduce((n,f)=>n+f.size,0)>8*1024*1024) throw Error('单次最多导入 128 个文件，共 8 MiB。');
            const files=await Promise.all(input.map(async f=>({name:f.name,text:await f.text()})));
            if(id!==serial) return;
            const reply=await bridgeRequest('/api/v1/integrity','POST',{board_token:token,action:'hydrate',intent:cfg.intent,files});
            if(id!==serial || token!==state.boardToken || reply.board_token!==token) return;
            const {analysis,...intent}=reply.intent;
            form.elements.advanced.value=JSON.stringify({...analysis,...cfg,intent},null,2);
            form.querySelector('details').open=true;
            renderAutoBanner();
            main.textContent='已导入 '+files.length+' 个文件。请核对草稿和 confirmed 标记，保存后写入工程。';
            EpTelemetry.trackPrimaryAction('physics','integrity_import');
          } catch(err) { if(id===serial) main.textContent=err.message; }
          finally { picker.value=''; }
        };
        const collectAutoData=()=>{
          const intentData=state.intentData||{};
          const inference=intentData.analysis?.inference||null;
          const loads=Array.isArray(intentData.loads)?intentData.loads:[];
          const switchers=Array.isArray(intentData.analysis?.switchers)?intentData.analysis.switchers:[];
          const seen=new Set();
          const probes=[];
          const pushProbe=(net,refdes,tag)=>{
            if(!net||!refdes) return;
            const k=net+'\u0000'+refdes;
            if(seen.has(k)) return;
            seen.add(k);
            probes.push({net,refdes,tag:tag||''});
          };
          const pp=Array.isArray(inference?.primary_probe)&&inference.primary_probe.length>=2?inference.primary_probe:null;
          if(pp) pushProbe(String(pp[0]),String(pp[1]),'默认');
          for(const l of loads) {
            if(l&&l.net&&l.refdes) {
              const cur=Number.isFinite(Number(l.current_a))?Number(l.current_a).toFixed(3)+' A':'';
              pushProbe(String(l.net),String(l.refdes),cur);
            }
          }
          const loadFlow=inference?.load_flow_a&&typeof inference.load_flow_a==='object'?inference.load_flow_a:null;
          if(loadFlow) {
            for(const [net,refMap] of Object.entries(loadFlow)) {
              if(!refMap||typeof refMap!=='object') continue;
              for(const [refdes,amps] of Object.entries(refMap)) {
                const cur=Number.isFinite(Number(amps))?'上游折算 '+Number(amps).toFixed(3)+' A':'上游折算';
                pushProbe(String(net),String(refdes),cur);
              }
            }
          }
          return {inference,pp,probes,switchers};
        };
        const renderAutoBanner=()=>{
          const banner=form.querySelector('[data-auto-banner]');
          if(!banner) return;
          const {inference,pp,probes,switchers}=collectAutoData();
          if(active==='crosstalk') {
            const swNets=switchers.filter(s=>s&&s.net);
            if(swNets.length) {
              if(!form.elements.switch_net.value.trim()) {
                form.elements.switch_net.value=String(swNets[0].net);
              }
              const curSw=form.elements.switch_net.value.trim();
              const opts=swNets.map(s=>{
                const net=String(s.net);
                const topo=s.topology?' ('+String(s.topology).toUpperCase()+')':'';
                const loops=Array.isArray(s.hot_loops)&&s.hot_loops.length?' · '+s.hot_loops.length+' 段热回路':'';
                return '<option value="'+escapeHtml(net)+'"'+(curSw===net?' selected':'')+'>'+escapeHtml(net+topo+loops)+'</option>';
              }).join('');
              banner.hidden=false;
              banner.innerHTML='<span class="pi-auto-banner-msg">已从自动电源树识别 '+swNets.length+' 路开关节点，可直接点击「计算」或切换开关网络：</span>'+
                '<select class="pi-auto-pick" data-switch-pick aria-label="快捷选择自动识别的开关网络">'+opts+'</select>';
              const sel=banner.querySelector('[data-switch-pick]');
              if(sel) sel.onchange=()=>{
                form.elements.switch_net.value=sel.value;
                invalidate();
              };
              return;
            }
            if(inference) {
              banner.hidden=false;
              banner.innerHTML='<span class="pi-auto-banner-msg">自动电源树未发现可追踪的开关节点，可手动填写开关网络进行预览。</span>';
              return;
            }
            banner.hidden=true;
            banner.innerHTML='';
            return;
          }
          if(!inference && !probes.length) {
            banner.hidden=true;
            banner.innerHTML='';
            return;
          }
          const msg=pp
            ? '已从工程自动重建电源树（默认探针：'+escapeHtml(pp[0])+' · '+escapeHtml(pp[1])+'），可直接点击「计算」'
            : '已从工程自动识别 '+probes.length+' 个供电探针，可快捷选择或直接点击「计算」';
          const curKey=form.elements.net.value.trim()+'\u0000'+form.elements.load_ref.value.trim();
          const opts=['<option value="">— 快捷切换推断探针 —</option>'].concat(
            probes.map(p=>{
              const val=p.net+'\u0000'+p.refdes;
              const txt=p.net+' · '+p.refdes+(p.tag?' ('+p.tag+')':'');
              return '<option value="'+escapeHtml(val)+'"'+(curKey===val?' selected':'')+'>'+escapeHtml(txt)+'</option>';
            })
          ).join('');
          banner.hidden=false;
          banner.innerHTML='<span class="pi-auto-banner-msg">'+msg+'</span>'+
            (probes.length?'<select class="pi-auto-pick" data-probe-pick aria-label="快捷切换自动推断探针">'+opts+'</select>':'');
          const sel=banner.querySelector('[data-probe-pick]');
          if(sel) sel.onchange=()=>{
            if(!sel.value) return;
            const [net,refdes]=sel.value.split('\u0000');
            form.elements.net.value=net||'';
            form.elements.load_ref.value=refdes||'';
            invalidate();
          };
        };
        dialog._renderAutoBanner=renderAutoBanner;
        dialog.querySelector('[data-close]').onclick=()=>dialog.close();
        dialog.onclose=()=>{serial++;form.querySelector('.pi-run').disabled=false;};
        dialog.querySelectorAll('[data-analysis]').forEach(el=>el.onclick=()=>open(el.dataset.analysis));
        dialog.querySelector('[data-save]').onclick=async()=>{
          if(token!==state.boardToken) return;
          try {
            const {intent={},...analysis}=config();
            state.intentData={...state.intentData,...intent,schema_version:'0.2',analysis};
            state.intentDirty=true;
            await saveIntentToBridge();
            EpTelemetry.trackPrimaryAction('physics','integrity_save');
          } catch(e) { main.textContent=e.message; }
        };
        download.onclick=()=>{
          if (!last||token!==state.boardToken) return;
          const blob=new Blob([EpWatermark.weaveStructuredJson(JSON.stringify(last))],{type:'application/json'});
          const a=document.createElement('a');
          a.href=URL.createObjectURL(blob);a.download=active+'.json';a.click();
          setTimeout(()=>URL.revokeObjectURL(a.href),1000);
          EpTelemetry.track('artifact.export',{ws:'physics',format:'json'});
        };
        form.onsubmit=async e=>{
          e.preventDefault();
          if (token!==state.boardToken) {dialog.close();return;}
          const id=++serial;
          const submit=form.querySelector('.pi-run');
          submit.disabled=true;last=null;download.disabled=true;
          main.textContent='正在计算…';
          EpTelemetry.trackPrimaryAction('physics','integrity_run');
          try {
            const cfg=config();
            const response=await bridgeRequest('/api/v1/integrity','POST',{board_token:token,action:active,config:cfg},{timeoutMs:180000});
            if(id!==serial || token!==state.boardToken || response.board_token!==token) return;
            last=response;download.disabled=false;
            IntegrityView.mount(main,response,item=>{dialog.close();locateTarget(item);});
          } catch(err) { if(id===serial) main.textContent=err.message; }
          finally { if(id===serial) submit.disabled=false; }
        };
      }
      if (token!==state.boardToken) {
        token=state.boardToken;
        const form=dialog.querySelector('form');
        form.reset();
        const {regulators,loads,series_links,models,analysis}=state.intentData||{};
        form.elements.advanced.value=JSON.stringify({...analysis,intent:{regulators,loads,series_links,models}},null,2);
        const pp=Array.isArray(analysis?.inference?.primary_probe)&&analysis.inference.primary_probe.length>=2
          ? analysis.inference.primary_probe : null;
        if (pp) {
          form.elements.net.value=String(pp[0]);
          form.elements.load_ref.value=String(pp[1]);
        } else {
          form.elements.net.value=$('railSelect')?.value||'';
        }
      }
      active=action;serial++;last=null;
      dialog.querySelector('[data-export]').disabled=true;
      dialog.querySelector('.pi-run').disabled=false;
      dialog.querySelectorAll('[data-analysis]').forEach(el=>el.setAttribute('aria-pressed',String(action===el.dataset.analysis)));
      dialog.querySelectorAll('label').forEach(label=>{
        const name=label.firstElementChild?.name;
        if(!name) return;
        const noise=noiseFields.has(name);
        label.style.display=(action==='margins'||name==='dx_mm'||noise===(action==='crosstalk'))?'':'none';
      });
      if (dialog._renderAutoBanner) dialog._renderAutoBanner();
      dialog.querySelector('.pi-main').textContent='核对参数后点击计算。可展开下方设置编辑配置。';
      if(!dialog.open) dialog.showModal();
      EpTelemetry.trackPrimaryAction('physics','integrity_'+action);
    }
    document.addEventListener('click',e=>{
      const target=e.target.closest?.('[data-integrity-open]');
      if(target) open(target.dataset.integrityOpen);
    });
  })();
