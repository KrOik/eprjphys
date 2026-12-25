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


def test_locating_split_keeps_layer_controls_below_metrics():
    _run_browser_probe(r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const html = require('node:fs').readFileSync('jlc-extension/iframe/index.html', 'utf8');
(async () => {
  const browser = await chromium.launch({
    channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome',
  });
  try {
    const page = await browser.newPage({viewport:{width:1360,height:920}});
    page.setDefaultTimeout(4000);
    await page.setContent(html.replace('EngineController.init();', `
      PhysicsPanel.setMode('advanced');
      const violations = Array.from({length:23}, (_,i)=>({
        id:'a'+i, net:'USB_P', kind:'antipad_void', severity_level:'warn',
        x_mm:5.6, y_mm:9.1, layer:'Top', ref_layer:'GND', length_mm:1.91
      }));
      state.analysis={summary:{net:'VCC',split_crossings_count:23,max_drop_mv:18.6},
        return_path_violations:violations};
      renderKpis();
      switchRightTab('splits');
    `));
    const handle = page.locator('#phySplitHandle');
    await handle.press('Shift+ArrowDown');
    const hero = page.locator('.ws-phy-hero');
    const preferred = (await hero.boundingBox()).height;
    await page.setViewportSize({width:1360,height:720});
    for (const i of [14, 4]) {
      await page.locator('#rightBody .loc-row').nth(i).click();
      const metrics = await page.locator('#phyKpiStrip').boundingBox();
      const layers = await page.locator('.ws-phy-hero .pane-head').boundingBox();
      assert.ok(layers.y >= metrics.y + metrics.height);
      assert.ok(await page.locator('.ws-phy-split').evaluate(el =>
        el.scrollTop === 0 && el.scrollHeight === el.clientHeight));
    }
    await page.setViewportSize({width:1360,height:920});
    assert.equal((await hero.boundingBox()).height, preferred);
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode=1; });
""")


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
      window.readRail = () => buildIntentPayloadForSave().rails[0];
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
    // Default recognition fills supply budget + load current/limit/weight (zero blank fields)
    assert.notEqual(await page.inputValue('.role-limit:not([data-idx])'),'');
    assert.equal(await page.inputValue('.role-curr'),'0.6');
    assert.notEqual(await page.inputValue('.role-limit[data-idx]'),'');
    assert.equal(await page.inputValue('.role-wt'),'1');
    // User manual input is freely allowed and overrides defaults cleanly
    await page.fill('.role-limit:not([data-idx])','0.5');
    await page.fill('.role-limit[data-idx]','0.9');
    await page.locator('.role-limit[data-idx]').blur();
    const rail = await page.evaluate(()=>window.readRail());
    assert.equal(rail.max_current_a,undefined);
    assert.equal(rail.supply_limit_a,0.5);
    assert.deepEqual(rail.load_limits_a,{R164:0.9});
    await page.fill('.role-curr','0.75');
    await page.fill('.role-wt','2.5');
    const railEdited = await page.evaluate(()=>window.readRail());
    assert.deepEqual(railEdited.sink_currents,{R164:0.75});
    assert.deepEqual(railEdited.sink_weights,{R164:2.5});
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
  'physics_impedance','physics_eda',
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
      // This isolated table fixture has no PCB canvas or layer selector.
      window.switchLayerIfAvailable = () => {};
      window.focusPcbCanvasAt = () => {};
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
    const tab = page.locator('[data-study=xtalk]');
    await tab.hover();
    await page.waitForSelector('#edsTermTip:visible');
    const termBox = await page.locator('#edsTermTip').boundingBox();
    assert.ok(termBox.y + termBox.height <= (await tab.boundingBox()).y ||
      termBox.y >= (await page.locator('.si-results').boundingBox()).y,JSON.stringify(termBox));
    await page.locator('#rightBody').evaluate(el=>el.scrollTop=530);
    const pos=await page.evaluate(()=>{
      const panel=document.querySelector('#rightBody');
      const result=panel.querySelector('.si-results');
      return [panel.scrollTop, panel.getBoundingClientRect().top + panel.clientTop,
        result.querySelector('th').getBoundingClientRect().top, result.scrollHeight-result.clientHeight];
    });
    assert(pos[0]>400 && Math.abs(pos[1]-pos[2])<1 && pos[3]<=1,JSON.stringify(pos));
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
    assert.match(await tip.innerText(),/100 kHz.*700\.0 mΩ/s);
    assert.equal(await page.locator('[data-cursor=freq] input[type=range]').count(),0);
    await hit.first().click();
    // Clicking the middle log sample moves the cursor on both linked plots.
    const cursors=await page.locator('[data-cursor=freq] .eds-mc-cursor').evaluateAll(lines=>
      lines.map(line=>{
        const hit=line.closest('svg').querySelector('.eds-mc-hit');
        return Math.abs(line.x1.baseVal.value-hit.x.baseVal.value-hit.width.baseVal.value/2);
      }));
    assert.equal(cursors.length,2);
    assert(cursors.every(error=>error<1),JSON.stringify(cursors));
    await hit.nth(1).hover();
    assert.match(await tip.innerText(),/300\.0 mΩ.*200\.0 mΩ/s);
    const silk=await browser.newPage({viewport:{width:1550,height:940},deviceScaleFactor:2});
    silk.setDefaultTimeout(4500);
    silk.on('pageerror',err=>errors.push(String(err)));
    const html=read('index.html').split("$('btnParseWarningsToggle').addEventListener")[0];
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


def test_overview_local_focus_in_browser():
    _run_browser_probe(OVERVIEW_PROBE)


OVERVIEW_PROBE = r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const html = require('node:fs').readFileSync('jlc-extension/iframe/index.html','utf8');
(async () => {
  const browser = await chromium.launch({
    channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome',
  });
  try {
    for (const edition of ['advanced','standard']) {
      const page = await browser.newPage({viewport:{width:1500,height:920}});
      page.setDefaultTimeout(3000);
      const errors = [];
      page.on('pageerror', e=>errors.push(String(e)));
      await page.setContent(html.replace('EngineController.init();', `
        PhysicsPanel.setMode('${edition}');
        state.boardToken = 'test';
        state.pcbSceneToken = boardSceneKey('test');
        state.pcbScene = {bbox_mm:[0,0,100,80],layers:[{name:'Top'},{name:'Bottom'}]};
        const finding = (id,severity_level,layer,x_mm,y_mm) => ({
          id,severity_level,layer,x_mm,y_mm,net:'VCC',category:'ir_drop',
          rule_code:'PHY_CURRENT_DENSITY',headline:'走线太窄',measured_text:'217 A/mm²',
          limit_text:'120 A/mm²',fix_steps:['建议加宽']
        });
        state.analysis = {summary:{net:'VCC'},heatmaps:[],findings:[
          finding('a','error','Top',20,30),finding('b','warn','Bottom',70,52),
          finding('c','warn','Top',0,35)
        ]};
        window.externalCalls = 0;
        locateInEda = () => window.externalCalls++;
        window.position = () => {
          const e = getPcbCanvasEngine(), t = e.activeTarget;
          if (!t) return [];
          const [x,y] = e.worldToScreen(t.xMm,t.yMm);
          return [
            t.id,
            e.activeLayer,
            Math.round(x - e.viewport.width / 2),
            Math.round(y - e.viewport.height / 2),
          ];
        };
        switchRightTab('overview');
        renderHeatmap();
      `));
      assert.deepEqual(errors,[]);
      if (edition==='standard') await page.click('#stdExpand');
      const table=page.locator('.phy-table-overview');
      assert.doesNotMatch(await table.innerText(),/走线太窄|217|120|建议加宽/);
      const check=async (id,layer)=>{
        await page.waitForFunction(
          ([id, layer]) => JSON.stringify(position()) === JSON.stringify([id, layer, 0, 0]),
          [id, layer],
        );
        assert.equal(await table.locator('.row-active').getAttribute('data-target-id'),id);
        assert.equal(await table.locator('details[open]').count(),0);
      };
      await table.locator('tr[data-target-id=a] .badge').click();
      await check('a','Top');
      await table.locator('tr[data-target-id=b] strong').click();
      await check('b','Bottom');
      await table.locator('tr[data-target-id=c] [data-finding-locate]').click();
      await check('c','Top');
      for (const key of ['warn','error','warn']) {
        await page.click('[data-overview-filter='+key+']');
        await check(...(key==='warn'?['b','Bottom']:['a','Top']));
      }
      await page.evaluate(() => {
        for (const key of ['error','warn','error','warn']) {
          document.querySelector('[data-overview-filter='+key+']').click();
        }
      });
      await page.evaluate(
        () => new Promise(resolve => requestAnimationFrame(
          () => requestAnimationFrame(() => resolve()),
        )),
      );
      await check('b','Bottom');
      await table.locator('summary').last().click();
      assert.equal(await table.locator('details[open]').count(),1);
      assert.equal(await page.evaluate(()=>position()[0]),'b');
      await table.locator('tr[data-target-id=c] strong').dblclick();
      await page.waitForFunction(()=>position()[0]==='c');
      assert.equal(await page.evaluate(()=>externalCalls),0);
      await page.click('[data-overview-filter=layout]');
      assert.equal(await table.count(),0);
      await page.waitForFunction(()=>position().length===0);
      await page.click('[data-overview-filter=error]');
      await check('a','Top');
      assert.deepEqual(errors,[]);
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""

def test_envelope_branch_canvas_focus():
    _run_browser_probe(r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const html = require('node:fs').readFileSync('jlc-extension/iframe/index.html','utf8');
(async () => {
  const browser = await chromium.launch({
    channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome',
  });
  try {
    for (const edition of ['advanced','standard']) {
      const page = await browser.newPage({viewport:{width:1500,height:920}});
      page.setDefaultTimeout(3500);
      const errors = [];
      page.on('pageerror', e=>errors.push(String(e)));
      await page.setContent(html.replace('EngineController.init();', `
        PhysicsPanel.setMode('${edition}');
        state.boardToken = 'test';
        state.pcbSceneToken = boardSceneKey('test');
        state.pcbScene = {
          bbox_mm:[0,0,100,80],
          layers:[{name:'Top Layer'},{name:'VCC'},{name:'Bottom'}],
        };
        const branches = [
          {
            ref:'LED1', limiter:'via', i_max_a:1.25,
            bottleneck:{kind:'via', layer:'Top Layer→VCC', x_mm:6.83, y_mm:1.3},
          },
          {ref:'LED2',limiter:'thermal_neck',bottleneck:{layer:'Bottom',x_mm:0,y_mm:35}},
          {ref:'LED3',bottleneck:{x_mm:'',y_mm:3}}
        ];
        state.analysis={summary:{net:'+3V3',safe_current_envelope:{branches,
          version:3, summary_zh:'+3V3 供电能力待确认，请核对供电预算和负载电流。',
          decision:'unknown',source_refs:['U2'],power_budget:{estimated_onboard_a:0.2}
        }},heatmaps:[],findings:[]};
        state.activeLayer='Bottom';
        switchRightTab('${edition==='advanced'?'overview':'capacity'}');
        renderHeatmap();
        window.centered = (i) => {
          const e=getPcbCanvasEngine(), t=e.activeTarget, b=branches[i].bottleneck;
          if (!t || t.xMm!==b.x_mm || t.yMm!==b.y_mm || t.net!=='+3V3') return false;
          const [x,y]=e.worldToScreen(t.xMm,t.yMm);
          return e.activeLayer===(i?'Bottom':'Top Layer') && t.layer===b.layer.replace('→','->')
            && Math.abs(x-e.viewport.width/2)<1 && Math.abs(y-e.viewport.height/2)<1;
        };
      `));
      assert.deepEqual(errors,[]);
      assert.match(await page.locator('.sce-metrics').innerText(),/板载估计/);
      assert.doesNotMatch(await page.locator('.sce-summary').innerText(),/LED1|1\.25/);
      const rows=page.locator('.sce-branch-row');
      assert.equal(await rows.first().isVisible(),false);
      await page.locator('.sce-details summary').click();
      const selectors = [
        'td:first-child', '.sce-role-chip', '.sce-imax', '.badge', '.sce-bottleneck',
      ];
      for (const [col, selector] of selectors.entries()) {
        const i = col % 2;
        await rows.nth(i).locator(selector).click();
        await page.waitForFunction(i => centered(i), i);
        assert.equal(
          await page.locator('.sce-branch-row.row-active').getAttribute('data-branch-idx'),
          String(i),
        );
      }
      await rows.nth(2).click();
      assert.equal(await page.evaluate(()=>centered(0)),true);
      await rows.nth(1).press('Enter');
      await page.waitForFunction(()=>centered(1));
      assert.deepEqual(errors,[]);
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
""")
