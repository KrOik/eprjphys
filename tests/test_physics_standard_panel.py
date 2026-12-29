"""Exercise the standard panel through the same assembled iframe used in EDA."""

import pytest

from test_physics_result_views import _run_browser_probe

pytestmark = pytest.mark.browser


def test_physics_panel_modes_and_standard_workflow():
    _run_browser_probe(PANEL_PROBE)


PANEL_PROBE = r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const html = require('./tests/physics_browser_fixture.cjs')({ mockBridge: true });
(async () => {
  const browser = await chromium.launch({
    channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome',
  });
  try {
    const page = await browser.newPage({viewport:{width:1080,height:720}});
    const errors = [];
    page.on('pageerror', e=>errors.push(e.stack || String(e)));
    page.setDefaultTimeout(5000);
    const seed = () => {
      const { renderRailOptions } = window.__analysisFixture;
      const PhysicsComparison = window.__renderingFixture.comparison;
      traceWideningEnabled = () => true;
      const net = 'VDD', layer = 'Top Layer';
      const trace = {net,layer,x1:2,y1:3,x2:8,y2:3,w:0.2};
      const patch = {net,layer,patch_id:'p1',kind:'widen_trace',x_mm:5,y_mm:3,
        current_width_mm:0.2,target_width_mm:0.4,layer_display:'顶层',
        routes_mm:[{original:[2,3,8,3,0.2],points:[[2,3],[8,3]],widths:[0.4]}]};
      const power = {
        id:'f',category:'ir_drop',rule_code:'PHY_CURRENT_DENSITY',severity_level:'warn',
        net,layer,headline:'走线偏窄',x_mm:5,y_mm:3,fix_patch_ids:['p1'],
      };
      const layout = {id:'l',category:'layout',rule_code:'LAY_POUR_NECK',severity_level:'warn',
        net,layer,headline:'铺铜颈缩',x_mm:8,y_mm:3};
      const data = {
        board_token:'test',
        summary:{
          net,health_level:'warn',max_drop_mv:8,peak_j_a_per_mm2:68,
          split_crossings_count:80,layout_findings_count:1,primary_layer:layer,
        },
        layers:[layer],heatmaps:[],findings:[power],patches:[patch],layout_audit:{findings:[layout]},
        return_path_violations:[{id:'return1',severity_level:'warn',kind:'antipad_void'}],
        impedance:{violations_count:1,diff_pair_checks:[{passed:false}]}};
      const result = {ok:true,applied_patch_ids:['p1'],before:{max_drop_mv:8,peak_j_a_per_mm2:68},
          after:{max_drop_mv:6,peak_j_a_per_mm2:69}};
      window.seed = ()=>{
        state.boardToken = data.board_token;
        state.rails = [{net,source_refs:['U1'],sink_refs:['R1']}];
        renderRailOptions($('railSelect'),net);
        $('railSelect').disabled = false;
        state.pcbScene = {layers:[{name:layer}],bbox_mm:[0,0,10,6],traces:[trace]};
        state.pcbSceneToken = boardSceneKey(state.boardToken);
        applyAnalysisResult(data,'engine_cache',net,true,{silentBanner:true});
      };
      window.probe = ()=>({
        same:state.analysis===data, width:trace.w,mode:PhysicsPanel.mode(),
        unsupported:PhysicsComparison.geometry({...result,applied_patch_ids:[]},[patch],state.pcbScene),
        ambiguous:PhysicsComparison.geometry(result,[patch],{traces:[trace,trace]}),
      });
      window.calls = [];
      PerformanceGuard.confirmBeforeSolve = async()=>({allowed:true,performanceMode:false});
      window.__panelRequest = async path=>{
        window.calls.push(path);
        return path.endsWith('/what-if') ? result : {ok:true};
      };
    };
    const body = html.replace('EngineController.init();','('+seed.toString()+')();');
    await page.addInitScript(() => {
      try { localStorage.setItem('eprjphys.physicsPanel', 'advanced'); } catch {}
    });
    await page.route('**/*',r=>r.request().resourceType()==='document'
      ? r.fulfill({contentType:'text/html; charset=utf-8',body}) : r.abort());
    await page.goto('http://panel.test/');
    const visible = s=>page.locator(s).isVisible();
    await page.waitForSelector('#btnPhyGuideDemo');
    // Legacy eprjphys.physicsPanel=advanced migrates cleanly to the unified layout
    assert.equal(await page.evaluate(()=>localStorage.getItem('eprjphys.physicsPanel')), null);
    assert.equal(await page.locator('#cfgPhysicsPanel').count(), 0);
    assert.equal((await page.evaluate(()=>probe())).mode, 'standard');
    assert(!await visible('#rightTabs'));

    // Connect dialog offers engine drawer handoff; Settings dialog omits retired layout selector
    await page.click('#ctxProjectBtn');
    assert(await visible('#btnOpenEngineDrawer'));
    await page.click('#btnOpenEngineDrawer');
    assert(await page.evaluate(()=>document.getElementById('engineDrawer').open));
    await page.keyboard.press('Escape');
    assert(!await page.evaluate(()=>document.getElementById('engineDrawer').open));
    await page.click('#btnOpenSettings');
    assert.equal(await page.locator('#cfgPhysicsPanel').count(), 0);
    await page.click('#btnCancelSettingsDrawer');

    await page.evaluate(()=>seed());
    await page.waitForSelector('tr[data-group]');
    assert.equal(await page.locator('tr[data-group]').count(),4);
    assert.match(await page.innerText('#rightBody'),/80/);
    assert(await page.evaluate(()=>document.getElementById('rightBody').scrollHeight <=
      document.getElementById('rightBody').clientHeight + 1));
    // Primary parameters bar stays statically inside .ws-phy-root under #wsPanelPhysics (zero DOM reparenting)
    assert.equal(
      await page.evaluate(()=>document.querySelector('.ws-phy-params').parentElement.className),
      'ws-phy-root',
    );
    assert.equal(
      await page.evaluate(()=>document.querySelector('.ws-phy-params').closest('#wsPanelPhysics')?.id),
      'wsPanelPhysics',
    );
    assert(await visible('#btnStitchToggle'));
    await page.locator('tr[data-group]').filter({hasText:'布局布线'}).click();
    assert.match(await page.innerText('#rightBody'),/铺铜颈缩/);
    await page.click('#stdBack');
    await page.click('[data-std-menu="display"]');
    await page.click('#stdMenu [data-filter="chkFieldContours"]');
    assert(!await page.isChecked('#chkFieldContours'));
    await page.keyboard.press('Escape');
    assert(!await visible('#stdMenu'));
    await page.click('[data-open-group]');
    assert(await visible('#edsInspectorBody [data-std-preview]'));
    await page.click('[data-std-preview]');
    await page.waitForSelector('#stdComparison canvas');
    assert.equal(await page.locator('#stdComparison canvas').count(),2);
    assert.match(await page.innerText('#stdComparison'),/需复核/);
    assert.deepEqual(await page.evaluate(()=>probe()),{
      mode:'standard',same:true,width:0.2,unsupported:null,ambiguous:null});
    assert.deepEqual(
      await page.evaluate(()=>calls.filter(p=>p.includes('what-if')||p.includes('apply'))),
      ['/api/v1/what-if'],
    );
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.click('#stdExportTrial'),
    ]);
    const report = require('node:fs').readFileSync(await download.path(),'utf8');
    assert.match(report,/未修改 PCB/);
    assert.match(report,/6\.000/);
    assert.match(report,/0\.200 → 0\.400/);
    await page.uncheck('[data-pick]');
    assert(await page.isDisabled('[data-retry]'));
    await page.click('#stdBack');
    assert.equal(await page.locator('#stdComparison canvas').count(),0);

    // Unified Signal & Return menu consolidates splits, impedance, zprofile, crosstalk,
    // return-path thresholds, and ground-return workbench jump.
    await page.click('#btnSignalReturnMenu');
    assert(await visible('#stdMenu [data-choice="splits"]'));
    assert(await visible('#stdMenu [data-choice="impedance"]'));
    assert(await visible('#stdMenu [data-integrity-open="zprofile"]'));
    assert(await visible('#stdMenu [data-integrity-open="crosstalk"]'));
    assert(await visible('#stdMenu [data-choice="returnPathParams"]'));
    assert(await visible('#stdMenu [data-choice="btnRailGndReturn"]'));
    await page.click('#stdMenu [data-choice="returnPathParams"]');
    assert(await visible('#phyDrawerHost #advBar'));
    assert(await page.evaluate(()=>document.getElementById('phyAdvParamsDrawer').open));

    // All three physics drawers stay statically inside #phyDrawerHost with zero reparenting
    await page.click('#btnStitchToggle');
    assert(await visible('#phyDrawerHost #stitchDrawer'));
    assert(!await visible('#advBar'));
    assert(await page.isDisabled('#btnStitchApply'));
    await page.click('#btnAdvToggle');
    assert(await visible('#phyDrawerHost #advBar'));
    assert(!await visible('#stitchDrawer'));
    await page.fill('#inputVoltage','4.2');
    await page.click('#btnIntentToggle');
    assert(await visible('#phyDrawerHost #intentDrawer'));
    assert(!await visible('#advBar'));
    assert.deepEqual(
      await page.evaluate(()=>['stitchDrawer','advBar','intentDrawer'].map(
        id => document.getElementById(id).parentElement.id,
      )),
      ['phyDrawerHost','phyDrawerHost','phyDrawerHost'],
    );
    await page.click('.eds-rail-item[data-ws=review]');
    assert(!await visible('#stdActions'));
    await page.click('.eds-rail-item[data-ws=physics]');
    assert(await visible('#phyDrawerHost #intentDrawer'));
    assert.equal(await page.inputValue('#inputVoltage'),'4.2');
    assert.equal(await page.locator('#railSelect').count(),1);
    assert(await page.evaluate(()=>probe().same));
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""
