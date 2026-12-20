"""Check the shared layout preference in the assembled extension, without a solver."""

from test_physics_result_views import _run_browser_probe


def test_workbench_task_views_and_advanced_layout():
    _run_browser_probe(WORKSPACE_PROBE)


WORKSPACE_PROBE = r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const html = require('node:fs').readFileSync('jlc-extension/iframe/index.html','utf8');
(async () => {
  const browser = await chromium.launch({
    channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome',
  });
  try {
    const page = await browser.newPage({viewport:{width:1080,height:720}});
    const errors = [];
    page.on('pageerror', e=>errors.push(String(e)));
    page.on('console', m=>{ if (m.text().includes('[EprjPhys render]')) errors.push(m.text()); });
    page.setDefaultTimeout(5000);
    const setup = function setup(){
      const commits = Array.from({length:6},(_,i)=>({
        commit_id:'abc00'+i+'ee',
        message:'Rev '+i,
        branch:'main',
        parent_ids:i ? ['abc00'+(i-1)+'ee'] : [],
      }));
      const ledger = commits.map(({commit_id},i)=>({commit_id,conditions_hash:'test',
        metrics:{worst_ir_drop_mv:9+i,worst_temp_rise_c:2+i*0.5,return_path_crossings:12-i,format_audit_errors:6-i,
          worst_peak_temp_c:27+i*0.5, constraint_violations:i+2}}));
      state.boardToken = 'demo';
      state.filename = 'review.epro2';
      Object.assign(state.vcs,{commits,ledger,headCommit:commits.at(-1),repoRoot:'fixture',branch:'main',
        boardPath:'review.epro2',initialized:true,
        diffData:{summary:{total_changes:1},ecn_items:[{id:'ecn1',action:'modified',type:'component',label:'U1',refdes:'U1'}]},
        ciReport:{target:'tapeout-signoff',status:'fail',exit_code:1,metrics:ledger.at(-1).metrics,
          stages:['S0','S1','S2','S3','S4','S5'].map((id,i)=>({id,status:i===4?'fail':'pass',executed:true})),
          findings:[{rule_id:'padcheck',stage:'S4',severity:'error',message:'焊盘净距不足',blocking:true}]},
      });
      window.clearBoard=()=>{state.boardToken=null;state.autoAnalyzeOnLoad=false;};
      window.singleRevision=()=>{state.vcs.ledger=ledger.slice(-1);Router.refreshActive();};
      window.refreshPanel=()=>Router.refreshActive();
      vcsRefreshAll=async()=>{};
      bridgeRequest=async()=>({ok:true});
      AppStore.refresh();
    };
    const body = html.replace('EngineController.init();','('+setup.toString()+')();');
    await page.route('**/*',r=>r.request().resourceType()==='document'
      ? r.fulfill({contentType:'text/html; charset=utf-8',body}) : r.abort());
    await page.goto('http://workbench.test/');
    const click = id=>page.click('#'+id);
    const workspace = name=>page.click('.eds-rail-item[data-ws='+name+']');
    const visible = async(s,want=true)=>assert.equal(
      await page.locator(s).first().isVisible(),
      want,
      s,
    );
    const edition = async mode=>{
      await click('btnOpenSettings');
      await page.selectOption('#cfgPhysicsPanel',mode);
      await click('btnSaveConnectDrawer');
    };
    await workspace('review');
    await visible('#wsRevMoveTol',false);
    await visible('.ws-rev-drawer-right .ws-rev-legend');
    await click('wbReviewOptions');
    await visible('#wsRevMoveTol');
    await page.waitForFunction(()=>{
      const canvas = document.getElementById('wsRevCanvas');
      return canvas.height === Math.floor(canvas.getBoundingClientRect().height * devicePixelRatio);
    });
    await page.evaluate(()=>refreshPanel());
    await visible('#wsRevMoveTol');
    await workspace('signoff');
    await visible('.so-stage-grid');
    await visible('.so-finding-row');
    await visible('.so-kpi-grid',false);
    await click('wbSignoff-checks');
    await visible('[data-gate-run="dfm"]');
    await visible('#wbCollision');
    await visible('#wbMargins');
    await click('wbSignoff-metrics');
    await visible('.so-kpi-grid');
    await click('edsPrimaryActionBtn');
    await visible('.so-finding-row');
    await visible('#edsInspector:not(.collapsed)');
    await workspace('versions');
    await visible('#edsInspector.collapsed');
    await visible('.wsv-sidebar',false);
    await click('wbVersionRefs');
    await visible('.wsv-sidebar');
    await page.locator('.wsv-row[data-cid]').first().click();
    await visible('#edsInspector:not(.collapsed)');
    await workspace('analytics');
    await visible('#edsInspector.collapsed');
    await visible('.wsa-chart-wrap');
    await click('wbTrends-compare');
    await visible('#wsaRevA');
    await visible('.wsa-chart-wrap',false);
    await click('wbTrends-chart');
    await page.locator('.wsa-chart-wrap').first().click();
    await visible('#edsInspector:not(.collapsed)');
    await page.evaluate(()=>singleRevision());
    await visible('.wsa-chart-wrap .eds-trend-latest');
    await visible('.wsa-chart-wrap .eds-empty',false);
    assert(await page.isDisabled('#wbTrends-compare'));
    await edition('advanced');
    await visible('.wsa-chart-wrap .eds-empty');
    await visible('#wsaRevA');
    await edition('standard');
    await visible('.wsa-chart-wrap .eds-empty',false);

    await page.evaluate(()=>clearBoard());
    await click('btnRailTopology');
    await visible('#topoInspector',false);
    await click('wbTopoList');
    await visible('#topoInspector');
    await click('btnRailGndReturn');
    await visible('#gndDxSelect',false);
    await click('wbGndOptions');
    await visible('#gndDxSelect');
    await click('wbGndDock');
    await click('wbField-scale');
    await visible('.gnd-plot-scale');
    await click('btnGndExpand');
    await visible('#gndMapLayerSelect');
    await click('btnRailSilkscreen');
    await visible('#silkVecDetails',false);
    await click('wbSilk-vector');
    await visible('#silkVecDetails[open]');
    await click('wbSilk-info');
    await visible('#silkSourceCard');
    await visible('#silkLegalDisclaimerCard');
    await click('btnRailRules');
    await page.fill('#wbRuleSearch','阻抗');
    await page.click('[data-rule-node="impedance"]');
    await visible('[data-ruletab="signal"].active');
    await visible('[data-rkey="impedanceTolPct"]');
    await click('btnRulesCloseX');

    await click('btnRailFilter');
    await page.fill('#fltR1Val','39');
    await click('wbFilterInputs-library');
    await visible('#fltPresetGrid');
    await click('wbFilterInputs-parts');
    assert.equal(await page.inputValue('#fltR1Val'),'39');
    await click('wbFilterPlot-circuit');
    await visible('#fltSchematicHost');
    await page.click('#fltModes [data-mode=esd]');
    await click('wbEsdInputs-limits');
    await visible('#fltEsdVoltage');
    await click('wbEsdResults-layout');
    await visible('#fltEsdTipsList');
    await page.click('#fltModes [data-mode=filter]');
    await edition('advanced');
    await visible('#wbFilterInputs',false);
    await visible('#fltPresetGrid');
    await visible('#fltSchematicHost');
    await visible('#fltBodeChart');
    assert.equal(await page.inputValue('#fltR1Val'),'39');
    await page.reload();
    await workspace('signoff');
    await visible('#wbSignoff',false);
    await visible('.so-stage-grid');
    await visible('.so-kpi-grid');
    await visible('#btnSoCollision3d');
    await edition('standard');
    await visible('#wbSignoff');
    await visible('.so-finding-row');
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""
