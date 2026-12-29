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
        ciReport:{target:'tapeout-signoff',status:'fail',exit_code:1,metrics:ledger.at(-1).metrics,
          stages:['S0','S1','S2','S3','S4','S5'].map((id,i)=>({id,status:i===4?'fail':'pass',executed:true})),
          findings:[{rule_id:'padcheck',stage:'S4',severity:'error',message:'焊盘净距不足',blocking:true}]},
      });
      window.clearBoard=()=>{state.boardToken=null;state.autoAnalyzeOnLoad=false;};
      window.restoreBoard=()=>{state.boardToken='demo';};
      window.openIntentLoads=()=>openIntentDrawer({fullSheet:true,subTab:'loads'});
      window.closeIntentLoads=()=>closeIntentDrawer();
      window.singleRevision=()=>{state.vcs.ledger=ledger.slice(-1);Router.refreshActive();};
      window.refreshPanel=()=>Router.refreshActive();
      window.runComparison=()=>vcsRunDiff({baseRef:commits.at(-2).commit_id,headRef:commits.at(-1).commit_id});
      window.checkRules = () => {
        state.boardSummary = {net_names:['VDD', 'GND'], component_refs:['U1']};
        openDesignRulesModal('mf_targets');
        return state.vcs.ciTarget;
      };
      window.checkManifest = async()=>{
        const original = window.requestFixture;
        let payload;
        window.requestFixture = async(path,method,body)=>{payload=body;return {ok:true};};
        try {
          await vcsGenerateCiTemplates();
          return [
            ManifestRulesEditor.gateNodes.at(-1).label,
            payload.project_name,
            payload.board_path,
          ];
        } finally { window.requestFixture=original; state.vcs.ciTplOpen=false; }
      };
      window.requestFixture=async path=>path.endsWith('/diff')
        ? {summary:{total_changes:1},ecn_items:[{id:'ecn1',action:'modified',type:'component',label:'U1',refdes:'U1'}]}
        : {ok:true};
      AppStore.refresh();
    };
    const body = html
      .replace('function createTransportModule() {', '$& bridgeRequest=(...args)=>window.requestFixture(...args);')
      .replace('function createWorkspaceModule() {', '$& vcsRefreshAll=async()=>{};')
      .replace('EngineController.init();','('+setup.toString()+')();');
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
    const openTool = async view => {
      await click('btnRailTools');
      await page.click('#edsToolsPopover [data-tool-view='+view+']');
    };
    const railIcons = () => page.locator('.eds-rail-icon svg, .eds-tools-item-icon svg').evaluateAll(
      icons => Object.fromEntries(icons.map(icon => [icon.dataset.icon, icon.outerHTML]))
    );
    const initialIcons = await railIcons();
    assert.equal(Object.keys(initialIcons).length, 12);
    assert.ok(initialIcons.tools);
    assert.ok(initialIcons.return);
    assert.ok(initialIcons.export);
    const edition = async mode=>{
      await click('btnOpenSettings');
      await page.selectOption('#cfgPhysicsPanel',mode);
      await click('btnSaveSettingsDrawer');
      assert.deepEqual(await railIcons(), initialIcons);
    };
    assert.deepEqual(await page.evaluate(()=>checkManifest()),['阻断策略','review','review.epro2']);
    assert.equal(await page.evaluate(()=>checkRules()), 'pr-fast');
    const checked = () => page.locator('[data-tgt-stage]:checked').evaluateAll(
      els => els.map(e => e.dataset.tgtStage),
    );
    assert.deepEqual(await checked(), ['netcheck','native_drc']);
    await visible('#mfTgtDx',false);
    await page.click('[data-mf-tgt="physics-full"]');
    assert.deepEqual(await checked(), ['semantic_diff','physics','constraints']);
    await visible('#mfTgtImp',true);
    await page.click('[data-mf-tgt="tapeout-signoff"]');
    assert.ok(await page.isChecked('#mfTgtCoupled'));
    for (const tab of ['power','signal','via','signoff']) {
      await page.click('[data-ruletab="'+tab+'"]');
      const nodes = await page.locator('[data-rule-node]').evaluateAll(
        els => els.map(e => e.dataset.ruleNode),
      );
      for (const id of nodes) {
        await page.locator('[data-rule-node="'+id+'"]').evaluate(e=>e.click());
        assert.ok(await page.locator('#rulesEditorPane').innerText(),id);
      }
    }
    await click('btnRulesCloseX');
    await page.evaluate(()=>openIntentLoads());
    await click('btnPiAddLoad');
    assert.equal(await page.locator('#mfRefs option').first().getAttribute('value'),'U1');
    assert.equal(await page.locator('#mfNets option').first().getAttribute('value'),'VDD');
    await page.evaluate(()=>closeIntentLoads());
    assert.deepEqual(errors,[]);
    assert.equal((await page.evaluate(()=>runComparison())).summary.total_changes,1);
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
    await visible('.so-stage-grid',false);
    await page.selectOption('#soTargetSelect','tapeout-signoff');
    await visible('.so-stage-grid');
    await visible('.so-guide-details[open] .so-flow-node');
    await page.click('.so-guide-details > summary');
    await page.evaluate(()=>refreshPanel());
    await visible('.so-guide-details');
    await visible('.so-flow-node',false);
    await click('wbSignoff-guide');
    await visible('.so-flow-node.is-optional .so-flow-opt');
    assert.ok(await page.locator('.so-flow-track').evaluate(track=>{
      const badge = track.querySelector('.is-optional .so-flow-opt').getBoundingClientRect();
      return badge.width > 0 && badge.right <= track.getBoundingClientRect().right &&
        track.scrollWidth <= track.clientWidth;
    }));
    await click('wbSignoff-overview');
    await visible('.so-finding-row');
    await visible('.so-kpi-grid',false);
    await click('wbSignoff-checks');
    await visible('.so-guide-details',false);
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

    const fits = async selector => {
      const clipped = await page.locator(selector).evaluateAll(nodes => nodes.filter(el => {
        const style = getComputedStyle(el);
        const ctx = document.createElement('canvas').getContext('2d');
        ctx.font = style.fontSize + ' ' + style.fontFamily;
        const needed = ctx.measureText(el.placeholder || '6').width + 18;
        const inner = el.offsetWidth - 2 - parseFloat(style.paddingLeft)
          - parseFloat(style.paddingRight);
        return inner < needed;
      }).map(el=>el.id));
      assert.deepEqual(clipped,[]);
    };
    await workspace('physics');
    await visible('#inputCurrent');
    await fits('#inputCurrent');
    await page.evaluate(()=>clearBoard());
    await openTool('topology');
    await page.click('#topoModes [data-mode=query]');
    await fits('#topoSearchInput,#topoHops');
    await visible('#topoInspector',false);
    await click('wbTopoList');
    await visible('#topoInspector');
    await page.evaluate(()=>restoreBoard());
    await openTool('gnd_return');
    await visible('#gndDxSelect',false);
    await click('wbGndOptions');
    await visible('#gndDxSelect');
    await page.click('#gndAdvSolverDrawer summary');
    await fits('#gndAdvSolverDrawer input[placeholder]');
    await page.click('#gndAdvSolverDrawer summary');
    await click('btnGndExpand');
    await click('wbGndDock');
    await visible('.gnd-plot-setup .gnd-checks');
    assert.equal(await page.locator('.gnd-plot-setup .gnd-checks label').evaluateAll(nodes =>
      new Set(nodes.map(el=>el.offsetTop)).size),2);
    assert.ok(
      await page.locator('.gnd-plot-setup .gnd-checks')
        .evaluate(el => el.scrollWidth <= el.clientWidth),
    );
    await click('wbField-scale');
    await visible('.gnd-plot-scale');
    await click('btnGndExpand');
    await visible('#gndMapLayerSelect');
    await openTool('silkscreen');
    await visible('#silkVecDetails',false);
    assert.equal(await page.locator('#silkCatTabs [data-cat=custom]').count(),0);
    const imageCard = page.locator('#silkMarkGrid .silk-mark-card[data-custom-image]:last-child');
    await imageCard.click();
    await visible('#silkCustomPanel');
    await visible('#silkModes [data-mode=custom][aria-pressed=true]');
    await page.click('#silkModes [data-mode=single]');
    await page.fill('#silkSearchInput','图片');
    await imageCard.locator('.silk-mark-add').click();
    await visible('#silkCustomPanel');
    await page.fill('#silkSearchInput','');
    await page.click('#silkModes [data-mode=single]');
    await page.selectOption('#silkPresetSelect',{index:1});
    await visible('#silkStatusBar');
    await page.click('#silkModes [data-mode=custom]');
    await visible('#silkStatusBar',false);
    await visible('#silkCustomPanel');
    await page.click('#silkModes [data-mode=single]');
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

    await openTool('filter');
    await page.selectOption('#fltQuickPreset','notch_60hz');
    const target = async()=>Number(await page.inputValue('#fltTargetFreqVal')) *
      Number(await page.inputValue('#fltTargetFreqUnit'));
    assert.ok(Math.abs(await target()-60)<0.01);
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
    await page.selectOption('#soTargetSelect','tapeout-signoff');
    await visible('#wbSignoff',false);
    await visible('.so-stage-grid');
    await visible('.so-guide-details[open] .so-flow-node');
    await visible('.so-kpi-grid');
    await visible('#btnSoCollision3d');
    await edition('standard');
    await visible('#wbSignoff');
    await visible('.so-finding-row');
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""
