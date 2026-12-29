  const PhysicsComparison = (() => {
    const esc = escapeHtml;
    /** @type {Array<[string, string, number]>} */
    const metrics = [
      ['max_drop_mv','最大压降 (mV)',3],
      ['peak_j_a_per_mm2','峰值电流密度 (A/mm²)',2],
      ['peak_temp_c','最高温度 (°C)',2],
      ['peak_temp_rise_c','最大温升 ΔT (K)',2],
      ['overloaded_vias_count','过孔过载 (个)',0],
    ];
    let dispose;
    function close() {
      activeResult = null;
      dispose?.();
      dispose = null;
      if ($('stdComparison')) $('stdComparison').style.opacity = '';
      $('stdExportTrial').hidden = true;
      $('stdExportTrial').onclick = null;
      $('stdComparison').hidden = true;
      $('stdComparison').replaceChildren();
    }

    // Only draw changes that can be matched to the original copper unambiguously.
    // The result's "patches" are new suggestions after solving, not the input.
    function geometry(result, patches, scene) {
      const ids = result?.applied_patch_ids;
      if (!result?.before || !result.after || !Array.isArray(scene?.traces) || !Array.isArray(ids) || !Array.isArray(patches) || result.skipped_patches?.length ||
          ids.length !== patches.length || !patches.length) return null;
      const remaining = new Set(ids);
      if (remaining.size !== ids.length) return null;
      const original = [], changed = [], addedPours = [];
      for (const p of patches) {
        if (!p || !remaining.delete(p.patch_id) || (p.kind !== 'widen_trace' && p.kind !== 'shove_trace') || !Array.isArray(p.routes_mm) || !p.routes_mm.length ||
            ![p.x_mm,p.y_mm,p.current_width_mm,p.target_width_mm].every(Number.isFinite)) return null;
        for (const route of p.routes_mm) {
          if (!route || typeof route !== 'object') return null;
          const {original:seg,points,widths,chamfers} = route;
          if (!Array.isArray(seg) || seg.length !== 5 || !seg.every(Number.isFinite) ||
              !Array.isArray(widths) || !widths.length || !Array.isArray(points) || points.length !== widths.length + 1 ||
              !points.every(pt=>Array.isArray(pt) && pt.length === 2 && pt.every(Number.isFinite)) ||
              !widths.every(w=>Number.isFinite(w) && w > 0)) return null;
          const matches = scene.traces.filter(t=>t && t.net === p.net && t.layer === p.layer &&
            [t.x1,t.y1,t.x2,t.y2,t.w].every((v,i)=>Math.abs(v-seg[i]) < 0.002));
          if (matches.length !== 1 || original.includes(matches[0])) return null;
          original.push(matches[0]);
          widths.forEach((w,i)=>{
            const [x1,y1] = points[i], [x2,y2] = points[i+1];
            changed.push({...matches[0],x1,y1,x2,y2,w});
          });
          if (Array.isArray(chamfers)) {
            for (const ring of chamfers) {
              if (!Array.isArray(ring) || ring.length < 3 ||
                  !ring.every(pt => Array.isArray(pt) && pt.length === 2 && pt.every(Number.isFinite))) return null;
              const ext = ring.map(pt => [pt[0], pt[1]]);
              addedPours.push({ net: p.net, layer: p.layer, ext, holes: [] });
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
    function metricValue(snap, key) {
      if (!snap || typeof snap !== 'object') return NaN;
      const direct = Number(snap[key]);
      if (snap[key] != null && Number.isFinite(direct)) return direct;
      if (key === 'peak_temp_rise_c' && snap.peak_temp_c != null && Number.isFinite(Number(snap.peak_temp_c))) {
        const amb = snap.ambient_temp_c != null && Number.isFinite(Number(snap.ambient_temp_c))
          ? Number(snap.ambient_temp_c)
          : (state.analysis?.summary?.ambient_temp_c != null && Number.isFinite(Number(state.analysis.summary.ambient_temp_c))
              ? Number(state.analysis.summary.ambient_temp_c)
              : NaN);
        if (Number.isFinite(amb)) return Number(snap.peak_temp_c) - amb;
      }
      return NaN;
    }
    function rows(result) {
      return metrics.flatMap(([key,title,digits])=>{
        const a = metricValue(result.before, key), b = metricValue(result.after, key);
        if (![a,b].every(Number.isFinite)) return [];
        const delta = Number((b-a).toFixed(digits));
        const isTemp = title.includes('°C') || title.includes('(K)');
        const change = delta ? (delta > 0 ? '+' : '') + fmtNum(delta,digits) + (isTemp ? ' K' : '') : '无变化';
        return [{title,a:fmtNum(a,digits),b:fmtNum(b,digits),change,delta}];
      });
    }
    function localMetric(value) {
      return typeof value === 'number' || (typeof value === 'string' && value.trim()) ? Number(value) : NaN;
    }
    function localRows(result) {
      const loc = (typeof resolveWhatIfLocalBenefit === 'function')
        ? resolveWhatIfLocalBenefit(result)
        : (result && result.local_roi);
      if (!loc || typeof loc !== 'object') return { loc: null, items: [] };
      const items = [];
      const bJ = localMetric(loc.before_local_peak_j_a_per_mm2);
      const aJ = localMetric(loc.after_local_peak_j_a_per_mm2);
      if (Number.isFinite(bJ) && Number.isFinite(aJ)) {
        const dJ = Number((aJ - bJ).toFixed(2));
        const pct = bJ > 1e-9 ? ' (' + (dJ > 0 ? '+' : '') + fmtNum((dJ / bJ) * 100, 1) + '%)' : '';
        items.push({
          title: '局部细颈峰值电流密度 (A/mm²)',
          a: fmtNum(bJ, 2),
          b: fmtNum(aJ, 2),
          change: dJ ? ((dJ > 0 ? '+' : '') + fmtNum(dJ, 2) + pct) : '无变化',
          delta: dJ,
        });
      }
      const bV = localMetric(loc.before_local_drop_mv);
      const aV = localMetric(loc.after_local_drop_mv);
      if (Number.isFinite(bV) && Number.isFinite(aV)) {
        const dV = Number((aV - bV).toFixed(3));
        const pct = bV > 1e-9 ? ' (' + (dV > 0 ? '+' : '') + fmtNum((dV / bV) * 100, 1) + '%)' : '';
        items.push({
          title: '局部细颈跨距压差 (mV)',
          a: fmtNum(bV, 3),
          b: fmtNum(aV, 3),
          change: dV ? ((dV > 0 ? '+' : '') + fmtNum(dV, 3) + pct) : '无变化',
          delta: dV,
        });
      }
      const bW = localMetric(loc.before_effective_width_mm);
      const aW = localMetric(loc.after_effective_width_mm);
      if (Number.isFinite(bW) && Number.isFinite(aW) && aW > bW) {
        const gain = aW - bW;
        const gainPct = bW > 1e-9 ? ((gain / bW) * 100) : 0;
        items.push({
          title: '局部等效过流宽度 (mm)',
          a: fmtNum(bW, 3),
          b: fmtNum(aW, 3),
          change: '+' + fmtNum(gain, 3) + ' (+' + fmtNum(gainPct, 1) + '%)',
          delta: -gain,
        });
      }
      const bT = localMetric(loc.before_local_peak_temp_c ?? loc.before_peak_temp_c);
      const aT = localMetric(loc.after_local_peak_temp_c ?? loc.after_peak_temp_c);
      if (Number.isFinite(bT) && Number.isFinite(aT)) {
        const dT = Number((aT - bT).toFixed(2));
        items.push({
          title: '局部峰值温度 (°C)',
          a: fmtNum(bT, 2),
          b: fmtNum(aT, 2),
          change: dT ? ((dT > 0 ? '+' : '') + fmtNum(dT, 2) + ' K') : '无变化',
          delta: dT,
        });
      }
      return { loc, items };
    }
    function currentRailNet() {
      const analysisNet = state.analysis && state.analysis.summary && state.analysis.summary.net;
      if (analysisNet) return String(analysisNet);
      const railEl = typeof $ === 'function' ? $('railSelect') : null;
      return railEl && railEl.value ? String(railEl.value) : '';
    }
    function matchingFailureForResult(result) {
      const curNet = currentRailNet();
      const resNet = result && result.net ? String(result.net) : '';
      const matches = (fail) => {
        if (!fail || typeof fail !== 'object') return false;
        if (fail.boardToken && state.boardToken && fail.boardToken !== state.boardToken) return false;
        if (fail.net && curNet && String(fail.net) !== curNet) return false;
        if (fail.net && resNet && String(fail.net) !== resNet) return false;
        return true;
      };
      if (result && matches(result._supersededByFailedPreview)) return result._supersededByFailedPreview;
      if ((!resNet || !curNet || resNet === curNet) && matches(state.lastPreviewFailure)) {
        return state.lastPreviewFailure;
      }
      return null;
    }
    function historicalBannerHtml(result) {
      const fail = matchingFailureForResult(result);
      if (!fail) return '';
      const label = fail.kind === 'dc_via_study'
        ? '历史试算记录（最近一次预览压降未通过）'
        : '历史试算记录（最近一次试算未通过）';
      return '<div class="std-whatif-historical" data-historical-trial="1" style="margin-bottom:6px;padding:6px 8px;background:var(--bg-recessed);border-left:3px solid var(--verdict-warn);border-radius:var(--radius);font-size:var(--fs-meta);white-space:normal;overflow-wrap:anywhere;line-height:1.45;">' +
        '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">' +
          '<span class="badge warn">' + esc(label) + '</span>' +
          '<span class="badge info">' + esc(fail.previewScopeTag || '预览压降范围：全负载引脚严格连通校验') + '</span>' +
        '</div>' +
        '<div style="margin-top:4px;color:var(--text-secondary);white-space:normal;overflow-wrap:anywhere;line-height:1.45;">' + esc(fail.message || '') +
          (fail.scopeExplanation ? (' —— ' + esc(fail.scopeExplanation)) : '') +
        '</div>' +
      '</div>';
    }
    function table(result) {
      const scopeTxt = typeof formatWhatIfModelScopeText === 'function'
        ? formatWhatIfModelScopeText(result)
        : '求解范围：已连通主铜区全量重算';
      const { loc, items: locItems } = localRows(result);
      const histHtml = historicalBannerHtml(result);
      const scopeHtml = '<div class="whatif-scope-bar" style="margin-bottom:6px;font-size:var(--fs-meta);color:var(--text-secondary);display:flex;align-items:flex-start;gap:6px;flex-wrap:wrap;white-space:normal;overflow-wrap:anywhere;line-height:1.45;">' +
        '<span class="badge info">先试算</span><span style="white-space:normal;overflow-wrap:anywhere;min-width:0;">' + esc(scopeTxt) + '</span></div>';
      const locTable = locItems.length
        ? '<div style="margin-bottom:8px;"><div style="margin-bottom:4px;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">' +
          '<strong style="font-size:var(--fs-meta);">局部细颈收益</strong>' +
          (loc && loc.why_suggested_zh ? '<span class="whatif-local-why" style="font-size:var(--fs-meta);color:var(--text-secondary);white-space:normal;overflow-wrap:anywhere;line-height:1.45;">' + esc(loc.why_suggested_zh) + '</span>' : '') +
          '</div><table><thead><tr><th>局部指标</th><th>原始</th><th>试算后</th><th>变化</th></tr></thead><tbody>' +
          locItems.map(r=>`<tr><td>${esc(r.title)}</td><td>${r.a}</td><td>${r.b}</td>`+
            `<td class="${r.delta>0?'compare-delta bad':r.delta<0?'compare-delta good':''}">${esc(r.change)}</td></tr>`).join('') +
          '</tbody></table></div>'
        : '';
      const lowBadge = (loc && loc.global_bottleneck_elsewhere)
        ? ' <span class="badge info">全局峰值受限于其他主瓶颈</span>'
        : ((loc && loc.low_global_impact)
          ? ' <span class="badge info">全局总压降变化较小</span>'
          : '');
      const globalTable = '<div style="margin-bottom:4px;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">' +
        '<strong style="font-size:var(--fs-meta);">全局电源轨变化</strong>' + lowBadge + '</div>' +
        '<table><thead><tr><th>全局指标</th><th>原始</th><th>试算后</th><th>变化</th></tr></thead><tbody>'+
        rows(result).map(r=>`<tr><td>${r.title}</td><td>${r.a}</td><td>${r.b}</td>`+
          `<td class="${r.delta>0?'compare-delta bad':r.delta<0?'compare-delta good':''}">${r.change}</td></tr>`).join('')+'</tbody></table>';
      const diagHtml = (loc && loc.diagnostic_note_zh)
        ? '<div class="whatif-bottleneck-note" style="margin-top:6px;padding:6px 8px;background:var(--bg-recessed);border-left:3px solid var(--accent);border-radius:var(--radius);font-size:var(--fs-meta);color:var(--text-secondary);white-space:normal;overflow-wrap:anywhere;line-height:1.45;"><strong>瓶颈诊断：</strong>' + esc(loc.diagnostic_note_zh) + '</div>'
        : '';
      return histHtml + scopeHtml + locTable + globalTable + diagHtml;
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
    let activeResult = null;
    function syncHistoricalState() {
      const host = typeof $ === 'function' ? $('stdComparison') : null;
      if (!host || host.hidden || !activeResult) return;
      const fail = matchingFailureForResult(activeResult);
      let bannerEl = host.querySelector('.std-whatif-historical');
      if (fail) {
        host.style.opacity = '0.82';
        if (!bannerEl) {
          host.insertAdjacentHTML('afterbegin', historicalBannerHtml(activeResult));
        }
      } else {
        host.style.opacity = '';
        bannerEl?.remove();
      }
    }
    function open(result,patches,pair,exitPreview) {
      activeResult = result;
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
      const linked = /** @type {HTMLInputElement} */ (host.querySelector('[data-link]'));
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
      /** @type {NodeListOf<HTMLButtonElement>} */ (host.querySelectorAll('[data-layer-index]')).forEach((b,i)=>b.onclick=()=>focus(patches.find(p=>p.layer===layers[i])));
      /** @type {HTMLButtonElement} */ (host.querySelector('[data-fit]')).onclick = ()=>focus(current);
      /** @type {NodeListOf<HTMLButtonElement>} */ (side.querySelectorAll('[data-focus]')).forEach((b,i)=>b.onclick=()=>focus(patches[i]));
      const picked = ()=>Array.from(/** @type {NodeListOf<HTMLInputElement>} */ (side.querySelectorAll('[data-pick]:checked')),el=>patches[Number(el.dataset.pick)]);
      const retry = /** @type {HTMLButtonElement} */ (side.querySelector('[data-retry]'));
      /** @type {NodeListOf<HTMLInputElement>} */ (side.querySelectorAll('[data-pick]')).forEach(el=>el.onchange=()=>{retry.disabled = !picked().length;});
      retry.onclick = ()=>{
        const subset = picked();
        if (state.whatIfRunning || !subset.length) return;
        exitPreview();
        openSelectedRepairs(subset,true);
      };
      /** @type {HTMLButtonElement} */ (side.querySelector('[data-return]')).onclick = exitPreview;
      const observer = new ResizeObserver(()=>{ if (host.offsetWidth) focus(current); });
      observer.observe(host);
      unbind.push(Bus.on('pcb-ruler-unit', draw));
      dispose = ()=>{
        observer.disconnect();
        unbind.forEach(off=>off());
        views.forEach(({canvas, engine})=>{
          if (engine && typeof engine.destroy === 'function') engine.destroy();
          else if (engine && typeof engine.dispose === 'function') engine.dispose();
          if (canvas) {
            canvas.width = 0;
            canvas.height = 0;
          }
        });
      };
      focus(current);
      syncHistoricalState();
    }
    function ensureStitchAndComparisonLayoutStyles() {
      if (typeof document === 'undefined' || !document.head || typeof document.createElement !== 'function') return;
      if (typeof document.getElementById === 'function' && document.getElementById('epStitchPatchLayoutCss')) return;
      const styleEl = document.createElement('style');
      styleEl.id = 'epStitchPatchLayoutCss';
      styleEl.textContent =
        '#stdStitchList th:nth-child(1),#stdStitchList td:nth-child(1),' +
        '#stdStitchList th:nth-child(2),#stdStitchList td:nth-child(2),' +
        '#stdStitchList th:nth-child(4),#stdStitchList td:nth-child(4),' +
        '#stdStitchList th:nth-child(5),#stdStitchList td:nth-child(5),' +
        '#stdStitchList th:nth-child(6),#stdStitchList td:nth-child(6){white-space:nowrap;}' +
        '#stdStitchList td:nth-child(3){white-space:normal;overflow-wrap:anywhere;line-height:1.45;}' +
        '#dcViaStudyFailedCard,.dc-failed-preview-msg,.dc-failed-preview-scope,.dc-study-scope-tag,' +
        '.whatif-scope-bar,.whatif-bottleneck-note,.whatif-local-why,.std-whatif-historical' +
        '{white-space:normal;overflow-wrap:anywhere;}';
      document.head.appendChild(styleEl);
    }
    function bindRightBodyComparisonObserver() {
      ensureStitchAndComparisonLayoutStyles();
      if (typeof MutationObserver !== 'function' || typeof $ !== 'function' || typeof syncPatchComparisonUi !== 'function') return;
      const body = /** @type {HTMLDivElement & {_whatIfObserverBound?: boolean}} */ ($('rightBody'));
      if (!body || typeof body.nodeType !== 'number' || body._whatIfObserverBound) return;
      body._whatIfObserverBound = true;
      const obs = new MutationObserver(() => {
        const inPatches = state.activeRightTab === 'patches' || state.rightTab === 'patches';
        if (inPatches && (state.whatIfResult || state.dcViaStudyResult || state.lastPreviewFailure ||
            (typeof body.querySelector === 'function' && body.querySelector('#dcViaStudyFailedCard')))) {
          syncPatchComparisonUi(body);
        }
      });
      obs.observe(body, { childList: true });
    }
    if (typeof document !== 'undefined') {
      if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', bindRightBodyComparisonObserver, { once: true });
      } else {
        bindRightBodyComparisonObserver();
      }
    }
    return {geometry,open,close,results,syncHistoricalState};
})();
