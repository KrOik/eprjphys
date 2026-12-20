"""Exercise the real result components in a scrolling Chromium viewport."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_iframe_dialog_surfaces import _find_playwright_module

ROOT = Path(__file__).resolve().parents[1]


def _run_browser_probe(script):
    node = shutil.which("node")
    if not node or not (module := _find_playwright_module(node)):
        pytest.skip("Playwright or Node unavailable")
    result = subprocess.run(
        [node, "-"],
        input=script,
        encoding="utf8",
        cwd=ROOT,
        capture_output=True,
        timeout=75,
        env=dict(os.environ, PW_MODULE=module),
    )
    if "Executable doesn't exist" in result.stderr:
        pytest.skip("Chromium unavailable")
    assert result.returncode == 0, result.stderr


def test_physics_drawers_in_browser():
    _run_browser_probe(DRAWER_PROBE)


def test_result_views_in_browser():
    _run_browser_probe(PROBE)


DRAWER_PROBE = r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const html = require('node:fs').readFileSync('jlc-extension/iframe/index.html', 'utf8');
(async () => {
  const channel = process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome';
  const browser = await chromium.launch({channel});
  try {
    const page = await browser.newPage({viewport:{width:1760,height:950}});
    page.setDefaultTimeout(4000);
    // Keep the real panel boot and click handlers, supplying a long power tree offline.
    await page.setContent(html.replace('EngineController.init();', `
      PhysicsPanel.setMode('advanced');
      state.boardToken = 'test';
      const net = '1V05_AVDD_PHY0';
      state.rails = [{net, source_refs:['U23'], sink_refs:['R164']}];
      renderRailOptions($('railSelect'), net);
      applyIntentResponseToState({intent:{
        regulators:Array.from({length:20}, (_,i)=>({
          refdes:'U'+i, kind:'ldo', input_net:'3V3', output_net:net
        })),
        analysis:{inference:{load_flow_a:{[net]:{R164:0.6}}}},
        provenance:[{subject:'U23',reason:'3V3'}]
      }}, net);
    `));
    for (const id of ['btnStitchToggle', 'btnAdvToggle', 'btnIntentToggle']) {
      const button = page.locator('#'+id);
      const drawer = page.locator('#'+await button.getAttribute('aria-controls'));
      for (const open of [true, false]) {
        await button.click();
        assert.equal(await drawer.isVisible(), open);
        assert.equal(await button.getAttribute('aria-expanded'), String(open));
        await page.waitForFunction(([id,open]) => {
          const icon = getComputedStyle(document.getElementById(id), '::after');
          return (
            icon.content !== 'none'
            && new DOMMatrixReadOnly(icon.transform).a === (open ? -1 : 1)
          );
        }, [id,open]);
      }
    }
    await page.click('#btnIntentToggle');
    for (const width of [1760,1080,700]) {
      await page.setViewportSize({width,height:720});
      const fits = await page.evaluate(() => {
        const drawer = document.getElementById('intentDrawer');
        const tree = document.getElementById('autoPowerTreeSummary');
        const blocks = [...drawer.querySelectorAll('.apt-block,.intent-sec')];
        return drawer.scrollHeight > drawer.clientHeight
          && tree.scrollHeight <= tree.clientHeight + 1
          && blocks.every(e => e.scrollWidth <= e.clientWidth + 1);
      });
      assert(fits, 'Power tree clipped at width '+width);
    }
    await page.fill('.apt-reg-in[data-apt-reg-i="19"][data-apt-reg-k="voltage_v"]','1.05');
    await page.click('.apt-prov > summary');
    await page.click('#btnAddDeviceRow');
    await page.fill('.dev-ref','U23');
    assert.equal(await page.inputValue('.dev-ref'),'U23');
    assert.equal(await page.getAttribute('#btnIntentToggle','aria-expanded'),'true');
    assert.match(await page.innerText('#btnIntentToggle'),/供电与负载\*/);
  } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1});
"""


PROBE = r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const fs = require('node:fs');
const read = file => fs.readFileSync('jlc-extension/iframe/' + file, 'utf8');
const styles = read('index.html').split('<style>')[1].split('</style>')[0];
const scripts = ['core_state','store','components','term_help','physics_analysis',
  'physics_impedance',
  'physics_inspector','physics_tabs','gnd_charts','integrity']
  .map(n => read('src/js/'+n+'.js')).join('\n');
(async () => {
  const channel = process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome';
  const browser = await chromium.launch({channel});
  try {
    const page = await browser.newPage({viewport:{width:1280,height:820}});
    page.setDefaultTimeout(3500);
    const errors=[];
    page.on('pageerror', err => errors.push(String(err)));
    await page.setContent('<style>'+styles+'</style>'+
      '<div id="rightBody" class="eds-table-wrap" style="height:710px;overflow:auto"></div>');
    await page.addScriptTag({content:scripts});
    assert.deepEqual(errors,[]);
    await page.evaluate(() => {
      window.updateRailsTabBadge = () => {};
      window.invoke = tab => { state.activeRightTab=tab; renderRightPane(); };
      const row = (id, net, kind) => ({id,net,kind,category:'return_path',severity_level:'warn',
        x_mm:5.6,y_mm:9.1,layer:'Top',ref_layer:'GND02',length_mm:1.91});
      const a=row('a','DP','antipad_void'), b=row('b','DP_A','split_crossing');
      const c=row('c','HDMI+','layer_transition');
      state.boardToken='token';
      state.analysis={summary:{net:'VCC',split_crossings_count:2070},findings:[a,b,c],
        return_path_violations:[a],impedance:{single_ended_checks:[
          {net:'DP',passed:false,copper_thickness_um:35,er:4.2}]}};
      window.calls=[];
      window.bridgeRequest = async (path,method,body) => {
        if(method==='GET') {
          const query=new URL(path,'http://localhost').searchParams;
          const net=query.get('net'), kind=query.get('kind');
          if(net==='DP_A') await new Promise(resolve=>window.releaseFeed=resolve);
          const items=[a,b,c].filter(s=>(!net||net===s.net)&&(!kind||kind===s.kind));
          return {items,total:items.length,nets:['DP','DP_A','HDMI+'],kinds:{
            antipad_void:'经过过孔挖空区',split_crossing:'跨越铜皮缝隙',layer_transition:'换层缺回流地孔'}};
        }
        const action=path.split('/').at(-1);
        calls.push([action,body.force_refresh]);
        if(action==='readiness') return {missing_count:100,items:Array.from({length:100},(_,i)=>({
          subject:'DDR_'+i,missing:i?'target_ohm':'loss_tangent',category:i?'impedance':'stackup'
        }))};
        if(action==='channel') {
          const eye={high_mv:[120,100,90],low_mv:[-120,-100,-90]};
          return {lanes:[{nets:['DP'],tdr:{time_ps:[0,5,10],z_ohm:[45,50,55]},
            mixed_mode:{sdd21_db:-1.99,sdd11_db:-7.33,scd21_db:-8.18,sdc21_db:-8.18,
              max_scd21_db:-20,max_sdc21_db:-20},
            sbr:{phase_ui:[-.5,0,.5],target_ber:1e-12}, warnings:['assumed_series_resistance:R302'],
            equalization:{before:{pda:eye},after:{pda:eye,statistical_eye:eye,dfe_taps:[.1,.2,.3]}}}]};
        }
        if(action==='pdntarget')
          return new Promise(resolve => window.finishPdn = () => resolve({ics:[]}));
        throw new Error(action);
      };
      invoke('splits');
    });
    const rows=page.locator('#rightBody tbody tr');
    const net=page.locator('[data-issue-filter=net]');
    const kind=page.locator('[data-issue-filter=kind]');
    await net.selectOption('DP_A');
    await net.selectOption('HDMI+');
    await page.evaluate(()=>releaseFeed());
    assert.equal(await rows.count(),1);
    assert.match(await rows.innerText(),/HDMI\+/);
    await kind.selectOption('antipad_void');
    assert.equal(await rows.count(),0);
    await page.click('[data-issue-reset]');
    assert.equal(await rows.count(),3);
    await page.evaluate(()=>invoke('overview'));
    await net.selectOption('DP');
    assert.equal(await rows.count(),1);
    await rows.locator('td').nth(2).hover();
    assert.match(await page.innerText('.eds-result-hover'),/1.910 mm/);
    await page.click('[data-issue-reset]');
    await kind.selectOption({label:'经过过孔挖空区'});
    assert.equal(await rows.count(),1);
    await page.evaluate(()=>invoke('impedance'));
    await page.locator('tr[data-kind=se] td').nth(1).hover();
    assert.match(await page.innerText('.eds-result-hover'),/铜厚 35 µm.*εr 4.2/);
    await page.click('.si-study > summary');
    await page.waitForSelector('.si-readiness-table');
    await page.locator('.si-results').evaluate(el=>el.scrollTop=530);
    const pos=await page.evaluate(()=>{
      const panel=document.querySelector('.si-results');
      return [panel.scrollTop, panel.getBoundingClientRect().top,
        panel.querySelector('th').getBoundingClientRect().top];
    });
    assert(pos[0]>400 && Math.abs(pos[1]-pos[2])<1,JSON.stringify(pos));
    await page.selectOption('[data-rd=category]','stackup');
    assert.equal(await page.locator('.si-results tbody tr').count(),1);
    assert.equal(await page.evaluate(()=>calls.length),1);
    const study=key=>page.click('[data-study='+key+']');
    await study('channel');
    await page.locator('.si-eq-field[data-term=ctle]').hover();
    await page.waitForSelector('#edsTermTip:visible');
    assert.match(await page.innerText('#edsTermTip'),/连续时间线性均衡/);
    await page.locator('.si-mixed-lbl[data-term=scd21]').hover();
    await page.waitForFunction(()=>
      document.querySelector('#edsTermTip').innerText.includes('差模转共模'));
    await page.setViewportSize({width:2280,height:950});
    const fits=await page.evaluate(async()=>{
      const host=document.querySelector('#rightBody');
      host.style.height='300px';
      host.scrollTop=0;
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      const outer=host.getBoundingClientRect();
      return [...host.querySelectorAll('.eds-mc-svg')].map(svg=>{
        const r=svg.getBoundingClientRect();
        return [r.top-outer.top,outer.bottom-r.bottom,r.height,svg.viewBox.baseVal.width,r.width];
      });
    });
    assert.equal(fits.length,2);
    for(const [top,bottom,h,vw,w] of fits)
      assert(top>=0 && bottom>=0 && h>=100 && h<=180 && Math.abs(vw-w)<2,JSON.stringify(fits));
    await page.setViewportSize({width:1280,height:820});
    await page.evaluate(()=>document.querySelector('#rightBody').style.height='710px');
    const hit=page.locator('.eds-mc-hit');
    await hit.first().hover();
    const tip=page.locator('.eds-mc-tooltip:visible');
    assert.match(await tip.innerText(),/5.00 ps.*50.00 Ω/s);
    await hit.nth(1).hover();
    assert.match(await tip.innerText(),/UI.*100.0 mV.*-100.0 mV/s);
    await hit.first().click();
    assert.equal(await page.locator('.eds-mc-pin-callout').count(),1);
    const rect = await hit.first().boundingBox();
    await page.mouse.move(rect.x+rect.width*.2,rect.y+5);
    await page.mouse.down();
    await page.mouse.move(rect.x+rect.width*.8,rect.y+5,{steps:4});
    await page.mouse.up();
    assert.equal(await page.locator('.eds-mc-zoom-pill').count(),1);
    await hit.first().dblclick();
    assert.equal(await page.locator('.eds-mc-zoom-pill').count(),0);
    await study('pdntarget');
    await study('channel');
    assert.equal(await hit.count(),2);
    assert.match(await page.innerText('.si-study-status'),/缓存命中/);
    await study('pdntarget');
    await study('channel');
    await page.evaluate(()=>finishPdn());
    assert.equal(await hit.count(),2);
    assert.equal(await page.evaluate(()=>calls.length),3);
    await page.click('[data-eq-run]');
    assert.deepEqual(await page.evaluate(()=>calls.at(-1)),['channel',true]);
    await page.fill('[data-eq=ctle_max_db]','4');
    await study('channel');
    assert.equal(await page.evaluate(()=>calls.length),5);
    await page.evaluate(()=>invalidateBoardClientCache(state.boardToken));
    await study('channel');
    assert.equal(await page.evaluate(()=>calls.length),6);
    await page.evaluate(()=>IntegrityView.mount(document.querySelector('#rightBody'),{
      action:'zprofile',budgets:[],warnings:[],bandwidth:'full',profiles:[
        {net:'VCC',refdes:'U1',frequency_hz:[1e4,1e5,1e6],z_ohm:[.5,.7,.6],
         resistance_ohm:[.2,.3,.4],reactance_ohm:[.1,.2,.3],capacitors:[],status:'PASS'}]
    }));
    await hit.first().hover();
    assert.match(await tip.innerText(),/100.0 kHz.*0.700 Ω/s);
    await hit.first().click();
    assert.equal(await page.inputValue('[data-cursor=freq] input'),'1');
    await hit.nth(1).hover();
    assert.match(await tip.innerText(),/0.300 Ω.*0.200 Ω/s);
    const silk=await browser.newPage({viewport:{width:1550,height:940},deviceScaleFactor:2});
    silk.setDefaultTimeout(4500);
    silk.on('pageerror',err=>errors.push(String(err)));
    const html=read('index.html').split('// ===== Event Bindings & EDS Shell Boot =====')[0];
    await silk.setContent(html+`
      state.boardToken='silk';
      state.pcbSceneToken=boardSceneKey(state.boardToken);
      state.boardSummary={bbox_mm:[0,0,100,80]};
      state.pcbScene={bbox_mm:state.boardSummary.bbox_mm,layers:[{name:'顶层'},{name:'GND02'},{name:'底层'}],
        traces:[{layer:'顶层',x1:12,y1:15,x2:80,y2:20,w:2,net:'A'},
          {layer:'底层',x1:12,y1:50,x2:88,y2:50,w:2,net:'B'}]};
      SilkscreenWorkbench.bind();
      SilkscreenWorkbench.open();
      window.endTask = EngineController.trackRequest('识别地回流端口',true);
    })();</script>`);
    assert.deepEqual(errors,[]);
    assert.match(await silk.innerText('#edsComputeHudText'),/性能模式.*识别地回流端口/);
    await silk.evaluate(()=>window.endTask());
    assert.equal(await silk.isVisible('#edsComputeHud'),false);
    await silk.selectOption('#silkAnchorSelect','center');
    const pcb=silk.locator('#silkBoardCanvas');
    const pixels=()=>pcb.evaluate(c=>c.toDataURL());
    const r=await pcb.boundingBox();
    const base=await pixels();
    await silk.mouse.move(r.x+r.width/2,r.y+r.height/2);
    await silk.mouse.down();
    await silk.mouse.move(r.x+r.width/2+70,r.y+r.height/2+35,{steps:5});
    await silk.mouse.up();
    assert(Number(await silk.inputValue('#silkPosX'))>50);
    assert(Number(await silk.inputValue('#silkPosY'))<40);
    assert((await pixels())===base,'Moving the mark moved the PCB');
    await silk.click('[data-silk-side=bottom]');
    assert.equal(await silk.inputValue('#silkLayerSelect'),'4');
    assert.equal(await pcb.getAttribute('data-layer'),'底层');
    assert(await silk.isChecked('#chkSilkMirror'));
    assert((await pixels())!==base,'Copper layer did not change');
    await silk.selectOption('#silkLayerSelect','3');
    assert.equal(await pcb.getAttribute('data-layer'),'顶层');
    assert((await pixels())===base);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(err=>{console.error(err);process.exitCode=1});
"""
