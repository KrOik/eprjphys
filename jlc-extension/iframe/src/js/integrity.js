// Shared by the local bridge and the offline report. All values stay local.
  const IntegrityView = (() => {
    const esc = escapeHtml;
    const n = (v, d=2) => EDS.reading(v, d);
    const label = {
      PASS:'通过',
      FAIL:'未通过',
      INCOMPLETE:'输入不完整',
      DISCONNECTED:'断连',
      VRM_OUT_OF_REGULATION:'稳压失效',
      EXTERNAL_INPUT:'不适用（外部输入）',
      UNVERIFIED:'未验证',
      STALE:'已过期',
    };
    const missingFieldLabels = {
      load_step: '负载阶跃和斜率',
      dc_accuracy_pct_or_v: '稳压精度',
      ripple_mv: '纹波峰值',
      total_tolerance: '总容差',
      dc_tolerance: '直流容差',
      ac_tolerance: '交流容差',
    };
    const badge = (s, customLabel, customTitle) => {
      const level = s === 'PASS' ? 'pass'
        : (s === 'INCOMPLETE' || s === 'EXTERNAL_INPUT') ? 'skipped'
        : (s === 'UNVERIFIED' || s === 'STALE') ? 'warn'
        : 'fail';
      return EDS.VerdictBadge(level, {label: customLabel || label[s] || s, title: customTitle || (s==='UNVERIFIED' ? '试算输入待确认或缺少器件参数' : '')});
    };
    const metric = (key, value, unit, digits=2, staleInfo=null) => EDS.MetricAtom({
      label:key,value,unit,digits,compact:true,
      conditionsLabel:staleInfo?.label ? ('旧工况 '+staleInfo.label) : '',
      stale:staleInfo?.message || null,
    });
    const panel = (title, html, extraTag='') => '<section class="pi-section"><h3>'+esc(title)+extraTag+'</h3>'+html+'</section>';
    const table = (heads,rows) => '<table><thead><tr>'+heads.map(x=>'<th>'+esc(x)+'</th>').join('')+'</tr></thead><tbody>'+
      rows.map((cells,i)=>'<tr data-row="'+i+'">'+cells.map(x=>'<td>'+x+'</td>').join('')+'</tr>').join('')+'</tbody></table>';
    const select = (key, text, choices, value) => '<label>'+esc(text)+'<select data-pick="'+key+'">'+choices.map(([id,t])=>
      '<option value="'+esc(id)+'"'+(String(value)===String(id)?' selected':'')+'>'+esc(t)+'</option>').join('')+'</select></label>';
    const notify = action => { if (typeof EpTelemetry !== 'undefined' && EpTelemetry) EpTelemetry.trackPrimaryAction('physics', action); };
    function cursor(el,x,log,index,draw) {
      const span = log ? 0 : x.reduce((peak, v) => Math.max(peak, Math.abs(v)), 0);
      const timeFactor = !log && span > 0 && span < 1 ? (span < 0.001 ? 1e6 : 1000) : 1;
      const timeUnit = timeFactor === 1 ? 'µs' : timeFactor === 1000 ? 'ns' : 'ps';
      const axis = timeFactor === 1 ? x : EDS.scaleSeries(x, timeFactor);
      let current = Math.min(index,x.length-1);
      const redraw = GndCharts.mount(el, render => {
        const chart = (lines,unit,logY=false,markers=[]) => {
          // All PDN traces, including masks and capacitor curves, share one scale.
          const display = unit === 'Ω' ? { factor: 1000, unit: 'mΩ' }
            : unit === 'A' ? EDS.currentScale(lines.flatMap(line => line[1])) : { factor: 1, unit };
          return render({
            xValues:axis,xScale:log?'log':'linear',xFormat:log?'freq':'num',xUnit:log?'Hz':timeUnit,
            yScale:logY?'log':'linear',yUnit:display.unit,cursorIndex:current,interactiveFreq:true,
            width:560,height:226,markers,series:lines.map(([title,values],i)=>({id:'pi'+i,label:title,values:display.factor === 1 ? values : EDS.scaleSeries(values, display.factor)}))
          });
        };
        return draw(chart);
      }, i => { current = i; redraw(); notify('integrity_cursor'); });
    }
    function cursorBox(id) {
      return '<div data-cursor="'+id+'" class="pi-grid"></div>';
    }
    function paint(canvas,victim,noise,field,key,selected,onSelect) {
      const ctx=canvas.getContext('2d');
      const style=getComputedStyle(canvas);
      const color=k=>style.getPropertyValue(k).trim();
      const pos=color('--verdict-fail-fg'), neg=color('--accent-fg');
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
        /** @returns {[number, number]} */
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
      const host = /** @type {Window & {__epStampCanvas?: (canvas: HTMLCanvasElement) => void}} */ (window);
      if (typeof EpWatermark !== 'undefined' && EpWatermark) EpWatermark.applyToCanvas(canvas);
      else if (host.__epStampCanvas) host.__epStampCanvas(canvas);
      else window.addEventListener('load',()=>host.__epStampCanvas?.(canvas),{once:true});
    }
    function mount(root,data,locate,opts) {
      EDS.bindResultHover(root);
      let stale = opts && opts.stale ? opts.stale : null;
      const onRecalc = opts && typeof opts.onRecalc === 'function' ? opts.onRecalc : null;
      const ui={probe:0,source:0,victim:0,state:'high',bw:data.bandwidth,field:'e_v_m',segment:0};
      const isExternalEntry = r => Boolean(
        r && (
          r.kind === 'source' ||
          r.role === 'external_input' ||
          r.status === 'EXTERNAL_INPUT' ||
          (r.input_voltage_v == null && r.input_current_a == null &&
            (r.kind == null || /^(?:(?:USB|P|J|CN|CON|DC|PWR|BAT|BT|FPC)\d+|XT(?:30|60|90)(?:[_-]?\d+)?)$/i.test(String(r.refdes || '').trim())))
        )
      );
      const regRoleLabel = r => isExternalEntry(r) ? (r.role_label_zh || '外部输入端口')
        : (r.role_label_zh || ({ldo:'线性稳压器 (LDO)',switcher:'开关稳压器',isolated:'隔离电源'})[r.kind] || '有源稳压器');
      const render=()=>{
        root.classList.toggle('pi-results-stale', Boolean(stale));
        root.dataset.stale = stale ? 'true' : 'false';
        const staleTag = stale ? '<span class="pi-stale-tag">旧工况 '+esc(stale.label || '待重算')+'</span>' : '';
        const p=data.profiles[ui.probe],b=data.budgets[ui.probe]?.[ui.bw],dc=data.dc;
        const showNoise = data.action === 'crosstalk' || (!p && !b && !dc && Array.isArray(data.noise?.sources) && data.noise.sources.length > 0);
        const sources=showNoise ? (data.noise?.sources||[]) : [],source=sources[ui.source],victim=source?.victims[ui.victim];
        const wave=victim?.[ui.state][ui.bw],t=p?.transient;
        const tools=[
          data.profiles.length?select('probe','负载',data.profiles.map((q,i)=>[i,q.net+' · '+q.refdes]),ui.probe):'',
          select('bw','带宽',[['full','全带宽'],['scope','20 MHz']],ui.bw),
          sources.length?select('source','开关节点',sources.map((q,i)=>[i,q.net]),ui.source):'',
          victim?select('victim','接收网络',source.victims.map((q,i)=>[i,q.net]),ui.victim):'',
          victim?select('state','保持状态',[['high','高电平'],['low','低电平']],ui.state):'',
          source?select('field','近场',[['e_v_m','电场 E'],['h_a_m','磁场 H']],ui.field):'',
        ];
        const probeVerdict=b?.status || (data.action==='crosstalk' && wave && !data.noise.preview && victim.connected && data.status!=='INCOMPLETE' ?
          (wave.margin_pct>=0?'PASS':'FAIL') : p?.status||data.status);
        const verdict = probeVerdict==='PASS' && data.status==='INCOMPLETE' ? 'INCOMPLETE' : probeVerdict;
        const sections=[];
        if (stale) {
          sections.push('<div class="pi-stale-banner" data-pi-stale-banner role="status" aria-live="polite">'+
            '<span aria-hidden="true">⚠</span>'+
            '<span class="pi-stale-banner-text">'+esc(stale.message)+'</span>'+
            (onRecalc ? '<button type="button" class="pi-stale-recalc" data-pi-recalc>重新计算</button>' : '')+
          '</div>');
        }
        sections.push('<div class="pi-bar">'+(stale ? badge('STALE', undefined, stale.message) : badge(verdict))+tools.join('')+'</div>');
        if (data.warnings.length) sections.push('<div class="pi-notes">'+[...new Set(data.warnings)].map(esc).join('<br>')+'</div>');
        if (data.action==='zprofile' && !p) {
          sections.push('<div class="pi-warn-callout">未生成阻抗曲线。请核对目标电源与负载的焊盘、供电铜路及回流连接后重算。</div>');
        }
        if (p?.source_ref && dc) {
          const info = [
            esc(p.source_ref+' → '+p.refdes+' · '+p.net),
            dc.ideal_return ? '理想回流' : 'PCB 回流网 '+esc(p.ground_net),
            '直流负载 '+EDS.currents([p.load_current_a]),
          ];
          if (p.step_a!=null) info.push('阶跃 '+EDS.currents([p.step_a]));
          if (p.mesh?.dx_mm!=null) info.push('交流网格 '+n(p.mesh.dx_mm,3)+' mm');
          sections.push('<div class="pi-inf-badges" data-pi-probe-info>'+
            info.map(item=>'<span class="pi-inf-badge">'+item+'</span>').join('')+'</div>');
        }
        if (dc?.excluded_loads?.length) {
          sections.push('<details class="pi-section" data-pi-excluded-loads><summary>未纳入偏置的草稿旁支（'+
            dc.excluded_loads.length+'）</summary>'+table(['网络','位号','原因'],dc.excluded_loads.map(row=>
              [esc(row.net),esc(row.refdes),esc(row.reason)]))+'</details>');
        }
        if (data.inference && typeof data.inference === 'object') {
          const inf = data.inference;
          const cov = inf.coverage && typeof inf.coverage === 'object' ? inf.coverage : {};
          const items = [];
          if (inf.dx_mm != null) items.push('<span class="pi-inf-badge">'+(inf.auto_grid===false?'指定直流网格':'自动直流网格')+' <strong>'+n(inf.dx_mm,3)+' mm</strong></span>');
          if (Array.isArray(inf.primary_probe) && inf.primary_probe.length >= 2) {
            items.push('<span class="pi-inf-badge">默认探针 <strong>'+esc(inf.primary_probe[0]+' · '+inf.primary_probe[1])+'</strong></span>');
          }
          if (cov.converters_seen != null || cov.converters_resolved != null) {
            items.push('<span class="pi-inf-badge">转换级 <strong>'+esc((cov.converters_resolved??0)+'/'+(cov.converters_seen??0))+'</strong></span>');
          }
          if (cov.series_links != null) items.push('<span class="pi-inf-badge">串联支路 <strong>'+esc(String(cov.series_links))+'</strong></span>');
          if (cov.loads != null) items.push('<span class="pi-inf-badge">负载 <strong>'+esc(String(cov.loads))+'</strong></span>');
          if (cov.capacitors_modeled != null) {
            const capTxt = cov.capacitors_seen != null ? (cov.capacitors_modeled+'/'+cov.capacitors_seen) : String(cov.capacitors_modeled);
            items.push('<span class="pi-inf-badge">电容模型 <strong>'+esc(capTxt)+'</strong></span>');
          }
          if (cov.routed_switchers || cov.hot_branches) {
            items.push('<span class="pi-inf-badge">开关热回路 <strong>'+esc((cov.routed_switchers??0)+' 路 / '+(cov.hot_branches??0)+' 支路')+'</strong></span>');
          }
          const diagHtml = inf.return_diagnostic
            ? '<div class="pi-warn-callout">'+EDS.VerdictBadge('warn',{label:'回流连通性诊断'})+'<span>'+esc(String(inf.return_diagnostic))+'</span></div>'
            : '';
          if (items.length || diagHtml) {
            sections.push('<section class="pi-section pi-inference-card"><h3>自动电源树初筛摘要</h3>'+
              (items.length ? '<div class="pi-inf-badges">'+items.join('')+'</div>' : '')+
              diagHtml+'</section>');
          }
        }
        const curBudgetEntry = data.budgets?.[ui.probe];
        const missingList = curBudgetEntry?.missing_inputs || p?.missing_inputs || [];
        if (missingList.length) {
          const labelsZh = missingList.map(k => '<span class="pi-missing-chip">'+esc(missingFieldLabels[k] || k)+'</span>').join('');
          const impedance = data.action==='zprofile';
          sections.push('<div class="pi-missing-callout">'+
            EDS.VerdictBadge('skipped', { label: impedance?'尚无阻抗目标':'待补容差参数' })+
            '<span class="pi-missing-text">'+(impedance?'曲线可用于比较阻抗趋势。判定裕量需提供阻抗限值曲线，或补齐以下参数':'请为当前负载补齐以下参数')+'</span>'+
            '<span class="pi-missing-list">'+labelsZh+'</span></div>');
        }
        const isSignoffIncomplete = Boolean(
          data.status === 'INCOMPLETE' ||
          (dc && (dc.confirmed === false || dc.ideal_return)) ||
          missingList.length > 0 ||
          p?.invalid_input ||
          (Array.isArray(data.warnings) && data.warnings.some(w => /禁止用于签核|未确认|试算|仅供初筛|仅供预览/.test(String(w))))
        );
        if (isSignoffIncomplete && (b || dc?.loads?.length || dc?.regulators?.length)) {
          sections.push('<div class="pi-subtable-notice" role="note">⚠ 含试算或未确认输入，仅作初筛</div>');
        }
        const nums=[];
        if(p) nums.push(metric('最小阻抗裕量',p.margin_db,'dB',2,stale),metric('最差频点',p.worst_hz==null?null:p.worst_hz/1e6,'MHz',3,stale));
        if(t) nums.push(metric('阶跃跌落',t[ui.bw].undershoot_mv,'mV',2,stale),metric('释放过冲',t[ui.bw].overshoot_mv,'mV',2,stale));
        if(b) nums.push(metric('纹波合成',b.ripple_rss_mv,'mV',2,stale),metric('最小容差裕量',b.worst_margin_mv,'mV',2,stale));
        if(wave) nums.push(metric('接收峰值',wave.peak_mv,'mV',2,stale),metric('逻辑裕量',wave.margin_pct,'%',2,stale),metric('热回路电感',source.source.loop_nh,'nH',2,stale));
        if(nums.length) sections.push('<div class="pi-nums">'+nums.join('')+'</div>');
        const budgetBadge = r => stale ? badge('STALE')
          : (r.status === 'PASS' && isSignoffIncomplete) ? badge('UNVERIFIED')
          : badge(r.status);
        if(b) sections.push(panel('双侧电压容差 · mV',table(['分项','下侧偏差','上侧偏差','下限预算','上限预算','下侧裕量','上侧裕量','判定'],
          b.rows.map(r=>[({dc:'直流',ac:'交流',total:'合计'})[r.kind],...[r.used_mv,r.limit_mv,r.margin_mv].flatMap(v=>[n(v?.[0]),n(v?.[1])]),budgetBadge(r)])),staleTag));
        if(p) sections.push(cursorBox('freq'));
        if(t) sections.push(cursorBox('time'));
        if(p?.capacitors.length) sections.push(panel('逐颗电容降额',table(['位号','偏压 V','温度 °C','有效容值 µF','自谐振频率','额定范围'],
          p.capacitors.map(c=>[esc(c.refdes),n(c.voltage_v),n(c.temperature_c),n(c.effective_f*1e6,4),EDS.frequency(c.srf_hz),c.outside_rating?'超出':'范围内'])),staleTag));
        if(dc) {
          const loadBadge = r => stale ? badge('STALE')
            : (r.status === 'VRM_OUT_OF_REGULATION' || r.status === 'FAIL' || r.status === 'DISCONNECTED') ? badge(r.status)
            : (isSignoffIncomplete || r.status === 'UNVERIFIED' || r.status === 'INCOMPLETE' || r.confirmed === false || r.trial) ? badge('UNVERIFIED', '未验证', '负载或试算输入待确认')
            : badge('PASS');
          const regBadge = r => {
            if (stale) return badge('STALE');
            if (isExternalEntry(r)) return badge('EXTERNAL_INPUT');
            if (r.status === 'VRM_OUT_OF_REGULATION' || r.status === 'FAIL' || r.status === 'DISCONNECTED') return badge(r.status);
            const hasAutoRegSpec = Boolean(
              (r.kind === 'ldo' ? (r.dropout_v != null && r.input_range_v != null) : (r.input_range_v != null)) ||
              (r.field_provenance && (r.field_provenance.input_range_v || r.field_provenance.dropout_v))
            );
            if (r.confirmed === true && r.regulation_verified === false && !hasAutoRegSpec) {
              const limLabel = r.kind === 'ldo' ? '未验证（缺压差/输入范围）' : '未验证（缺输入电压范围）';
              return badge('UNVERIFIED', limLabel, r.missing_regulation_hint_zh || '请在器件表补充压差 V 或输入范围 V');
            }
            if (r.confirmed === false && hasAutoRegSpec) {
              return badge('UNVERIFIED', '待核对', '已按数据手册自动填写稳压器参数，核对确认后可用于签核');
            }
            if (isSignoffIncomplete || r.status === 'UNVERIFIED' || r.status === 'INCOMPLETE' || r.confirmed === false || r.trial || (r.regulation_verified === false && !hasAutoRegSpec)) {
              return badge('UNVERIFIED');
            }
            return badge('PASS', '稳压通过');
          };
          if (Array.isArray(dc.loads) && dc.loads.length) {
            sections.push(panel('负载引脚',table(['引脚','网络','电流','电压 V','跌落 mV','抬升 mV','判定'],dc.loads.map(r=>
              [esc(r.pin||r.refdes),esc(r.net),EDS.currents([r.current_a]),n(r.voltage_v,5),n(r.drop_mv),n(r.boost_mv),loadBadge(r)])),staleTag));
          }
          const regs = Array.isArray(dc.regulators) ? dc.regulators : [];
          const externalEntries = regs.filter(isExternalEntry);
          const activeRegs = regs.filter(r => !isExternalEntry(r));
          if (externalEntries.length) {
            const noRegNote = activeRegs.length === 0
              ? '<div class="pi-hint">本次从给定电源端口开始计算。未建模上游稳压器，无法判断其稳压与相间均流。</div>'
              : '';
            sections.push(panel('外部供电输入边界',table(['端口位号','角色','供电网络','端口电压 V','注入电流','稳压判定'],
              externalEntries.map(r=>[
                esc(r.refdes),
                '<span class="badge skipped">'+esc(regRoleLabel(r))+'</span>',
                esc(r.net),
                n(r.phase_voltages_v?.[0] ?? r.voltage_v,4),
                Array.isArray(r.phase_currents_a) && r.phase_currents_a.length ? EDS.currents(r.phase_currents_a) : '—',
                regBadge(r),
              ]))+noRegNote,staleTag));
          }
          if (activeRegs.length) {
            const regProvTag = (r) => {
              const fp = r && r.field_provenance;
              const entry = fp && (fp.efficiency_pct || fp.dropout_v || fp.input_range_v || fp.voltage_v);
              if (entry && typeof EpProvenance !== 'undefined' && EpProvenance) return EpProvenance.pillHtml(entry);
              return '';
            };
            sections.push(panel('稳压器与相间均流',table(['器件','角色','输出网络','输入 V','输入电流','各相电流','相差 mV','损耗 W','稳压状态'],
              activeRegs.map(r=>[
                esc(r.refdes) + regProvTag(r),
                '<span class="badge info">'+esc(regRoleLabel(r))+'</span>',
                esc(r.net),
                n(r.input_voltage_v,4),
                r.input_current_a != null ? EDS.currents([r.input_current_a]) : '—',
                Array.isArray(r.phase_currents_a) && r.phase_currents_a.length ? EDS.currents(r.phase_currents_a) : '—',
                n(r.imbalance_mv),
                n(r.loss_w,4),
                regBadge(r),
              ])),staleTag));
          }
          if(dc.thermal) sections.push(panel('热平衡', '<div class="pi-nums">'+metric('峰值温度',dc.thermal.peak_c,'°C',2,stale)+metric('热平衡误差',dc.thermal.heat_balance_error_w,'W',6,stale)+dc.thermal.clamp_heat_w.map((v,i)=>metric('夹持边 '+(i+1),v,'W',4,stale)).join('')+'</div>',staleTag));
        }
        const hotLoops = Array.isArray(source?.hot_loops) && source.hot_loops.length
          ? source.hot_loops
          : (Array.isArray(source?.source?.hot_loops) ? source.source.hot_loops : []);
        if(source) {
          if(hotLoops.length) {
            const hotLoopCols = locate
              ? ['支路 / 网络','器件引脚链','物理长度 mm','跨层过孔','分流权重','操作']
              : ['支路 / 网络','器件引脚链','物理长度 mm','跨层过孔','分流权重'];
            sections.push(panel('开关换流热回路',
              '<div class="pi-hotloops">'+
              table(hotLoopCols,
                hotLoops.map((leg, j) => {
                  const branchPart = (leg.branch ? esc(leg.branch)+' · ' : '') + esc(leg.net || '—') +
                    (leg.return_path ? ' <span class="pi-tag-ret">回流</span>' : '');
                  const chain = esc(leg.start || '—') + (leg.start_pin ? '.'+esc(leg.start_pin) : '') +
                    ' → ' + esc(leg.end || '—') + (leg.end_pin ? '.'+esc(leg.end_pin) : '');
                  const wt = leg.weight != null && Number.isFinite(Number(leg.weight))
                    ? (Number(leg.weight) * 100).toFixed(1) + '%' : '—';
                  const cells = [branchPart, chain, n(leg.length_mm, 2), String(leg.via_count ?? 0), wt];
                  if (locate) cells.push('<button type="button" class="btn btn-xs pi-locate-btn" data-pi-locate-loop="'+j+'">定位</button>');
                  return cells;
                })
              )+'</div><div class="pi-hint">单击或按回车选中，双击或点击「定位」可在 PCB 画布中定位并高亮。</div>',staleTag));
          }
          if(wave) sections.push('<div class="pi-grid">'+cursorBox('noise')+cursorBox('pulse')+'</div>');
          const segCols = locate
            ? ['段号','层','起点 mm','终点 mm','贡献 mV','操作']
            : ['段号','层','起点 mm','终点 mm','贡献 mV'];
          const details=wave?panel('峰值归因 · 红正蓝负','<canvas class="pi-path" role="img" aria-label="信号完整性峰值归因路径图" width="800" height="240"></canvas><div class="pi-segments">'+
              table(segCols,victim.segments.map((v,i)=>{
                const cells = [i+1,esc(v.layer),v.start.map(x=>n(x)).join(', '),v.end.map(x=>n(x)).join(', '),n(wave.segment_mv[i],5)];
                if (locate) cells.push('<button type="button" class="btn btn-xs pi-locate-btn" data-pi-locate-seg="'+i+'">定位</button>');
                return cells;
              }))+'</div>',staleTag):'';
          const units=ui.field==='e_v_m'?' V/m':' A/m';
          sections.push('<div class="pi-grid">'+details+panel('近场切片 · '+n(source.field.height_mm)+' mm · '+EDS.frequency(source.field_hz),
            '<canvas class="pi-field" role="img" aria-label="近场电磁分布切片图" width="640" height="480"></canvas><div class="pi-hint">0 — '+Math.max(...source.field[ui.field].flat()).toPrecision(4)+units+' · X '+n(source.field.x_mm[0])+' … '+n(source.field.x_mm.at(-1))+' mm · Y '+n(source.field.y_mm[0])+' … '+n(source.field.y_mm.at(-1))+' mm</div>',staleTag)+'</div>');
        }
        root.innerHTML=sections.join('');
        EDS.annotateTerms?.(root);
        if (typeof EDS !== 'undefined' && EDS && typeof EDS.attachCanvasSemantics === 'function') {
          const piPathCv = root.querySelector('.pi-path');
          if (piPathCv) EDS.attachCanvasSemantics(piPathCv, { label: '信号完整性峰值归因路径图', focusable: false });
          const piFieldCv = root.querySelector('.pi-field');
          if (piFieldCv) EDS.attachCanvasSemantics(piFieldCv, { label: '近场电磁分布切片图', focusable: false });
        }
        const recalcBtn = root.querySelector('[data-pi-recalc]');
        if (recalcBtn && onRecalc) recalcBtn.onclick = () => onRecalc();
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
          cursor(box('freq'),f,true,Math.max(0,f.indexOf(p.worst_hz)),chart=>
            panel(p.die_probe?'芯片内部阻抗':'焊盘驱动点阻抗',chart(lines,'Ω',true,bw>=0?[{xIndex:bw,label:'环路带宽'}]:[]),staleTag)+
            panel('电阻与电抗',chart([['R',p.resistance_ohm],['X',p.reactance_ohm]],'Ω'),staleTag));
        }
        if(t) cursor(box('time'),t.time_us,false,t[ui.bw].voltage_mv.indexOf(Math.min(...t[ui.bw].voltage_mv)),chart=>
          panel('负载阶跃',chart([['电流',t.current_a]],'A'),staleTag)+
          panel('闭环电压偏移',chart([[ui.bw==='scope'?'20 MHz':'全带宽',t[ui.bw].voltage_mv]],'mV'),staleTag));
        if(source) paint(root.querySelector('.pi-field'),null,null,source.field,ui.field);
        if(hotLoops.length) {
          const loopRows = root.querySelectorAll('.pi-hotloops [data-row]');
          const locateHotLoop = (j) => {
            loopRows.forEach((r, k) => r.setAttribute('aria-selected', String(k === j)));
            const leg = hotLoops[j];
            if (!leg || !locate) return;
            const pts = Array.isArray(leg.path_mm) ? leg.path_mm : [];
            const mid = pts.length ? pts[Math.floor(pts.length / 2)] : null;
            const target = { net: leg.net, refdes: leg.branch || leg.start };
            if (Array.isArray(mid) && mid.length >= 2) {
              target.x_mm = Number(mid[0]);
              target.y_mm = Number(mid[1]);
            }
            locate(target);
          };
          loopRows.forEach((row, j) => {
            const selectLoop = () => {
              loopRows.forEach((r, k) => r.setAttribute('aria-selected', String(k === j)));
            };
            if (typeof EDS !== 'undefined' && typeof EDS.bindKeyboardRow === 'function') {
              EDS.bindKeyboardRow(row, selectLoop, { selectGroup: loopRows });
            } else {
              row.setAttribute('tabindex', '0');
              row.onclick = selectLoop;
            }
            row.ondblclick = () => locateHotLoop(j);
            const locBtn = row.querySelector('[data-pi-locate-loop]');
            if (locBtn) {
              locBtn.addEventListener('click', (ev) => {
                ev.stopPropagation();
                locateHotLoop(j);
              });
            }
          });
        }
        if(wave) {
          const titles=['容性','感性','共享地','合计'];
          const ts=wave.waves_mv[0].map((_,j)=>1e6*j/source.frequency_hz[0]/wave.waves_mv[0].length);
          const curves=y=>y.map((values,j)=>[titles[j],values]);
          cursor(box('noise'),source.frequency_hz,true,0,chart=>panel('接收端谐波',chart(curves(wave.spectrum_mv),'mV'),staleTag));
          cursor(box('pulse'),ts,false,wave.peak_index,chart=>panel('接收端噪声',chart(curves(wave.waves_mv),'mV'),staleTag));
          const rows=root.querySelectorAll('.pi-segments [data-row]');
          const choose=(i,jump)=>{
            ui.segment=i;
            rows.forEach((row,j)=>row.setAttribute('aria-selected',String(i===j)));
            const v=victim.segments[i];
            if(jump && locate) locate({net:victim.net,layer:v.layer,x_mm:(v.start[0]+v.end[0])/2,y_mm:(v.start[1]+v.end[1])/2});
            paint(root.querySelector('.pi-path'),victim,wave,null,null,i,choose);
          };
          rows.forEach((row,j)=>{
            const activate = ()=>{choose(j,false); notify('integrity_segment');};
            if (typeof EDS !== 'undefined' && typeof EDS.bindKeyboardRow === 'function') {
              EDS.bindKeyboardRow(row, activate, { selectGroup: rows, selected: j === ui.segment });
            } else {
              row.setAttribute('tabindex', '0');
              row.onclick = activate;
            }
            row.ondblclick=()=>choose(j,true);
            const locBtn = row.querySelector('[data-pi-locate-seg]');
            if (locBtn) {
              locBtn.addEventListener('click', (ev) => {
                ev.stopPropagation();
                choose(j, true);
              });
            }
          });
          choose(ui.segment,false);
        }
      };
      render.setStale = nextStale => {
        const nextObj = nextStale || null;
        const same = Boolean(stale) === Boolean(nextObj) &&
          (!stale || (stale.label === nextObj.label && stale.message === nextObj.message));
        if (same) return;
        stale = nextObj;
        render();
      };
      render.isStale = () => Boolean(stale);
      render();
      return render;
    }
    return {mount};
  })();
