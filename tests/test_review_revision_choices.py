"""Exercise revision selection in the assembled design review workspace."""

from test_physics_result_views import _run_browser_probe


def test_review_revision_choices():
    _run_browser_probe(REVIEW_PROBE)


REVIEW_PROBE = r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const html = require('node:fs').readFileSync('jlc-extension/iframe/index.html','utf8');
(async () => {
  const browser = await chromium.launch({
    channel: process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome',
  });
  try {
    const page = await browser.newPage({viewport:{width:900,height:620}});
    page.setDefaultTimeout(3500);
    const errors = [];
    page.on('pageerror', e=>errors.push(String(e)));
    page.on('console', m=>{ if (m.text().includes('[EprjPhys render]')) errors.push(m.text()); });
    function setup(){
      const first = {
        commit_id:'c924744b',
        message:'自动基线：首次读取 PCB',
        parent_ids:[],
        timestamp_utc:'2026-02-01T09:30Z',
      };
      const second = {
        commit_id:'abcd1234',
        message:'调整电源走线',
        parent_ids:[first.commit_id],
        timestamp_utc:'2026-02-02T09:30Z',
      };
      const v = state.vcs;
      state.boardToken='test';
      state.filename='test.epro2';
      Object.assign(v,{commits:[first,second],headCommit:second,repoRoot:'fixture',branch:'main',
        boardPath:state.filename,initialized:true,boardStatus:{state:'clean'},tags:[{name:'v1',commit_id:first.commit_id}]});
      window.refreshHistory=()=>vcsRefreshAll({silent:true});
      window.requestFixture=async path=>path.endsWith('/status') ? {
        initialized:true, branch:'main', head_commit:v.headCommit,
        board_status:v.boardStatus, tags:v.tags,
      } : {commits:v.commits};
      window.pair=()=>[v.diffBaseRef,v.diffHeadRef];
      window.fixture=(count,status)=>{
        v.commits=[first,second].slice(0,count);
        v.headCommit=v.commits.at(-1);
        v.boardStatus={state:status};
        v.diffData=null;
        AppStore.refresh();
        Router.refreshActive();
      };
      window.deep=()=>Router.navigate('review',{baseRef:'v1',headRef:'HEAD'});
      window.diffFixture=async()=>v.diffData={summary:{total_changes:0},ecn_items:[]};
      AppStore.refresh();
    }
    // Both local callers and exported callbacks must see the same doubles.
    const body=html
      .replace('function createTransportModule() {', '$& bridgeRequest=(...args)=>window.requestFixture(...args);')
      .replace('function createWorkspaceModule() {', '$& vcsRunDiff=(...args)=>window.diffFixture(...args);')
      .replace('EngineController.init();','('+setup.toString()+')();');
    await page.route('**/*',r=>r.request().resourceType()==='document'
      ? r.fulfill({contentType:'text/html; charset=utf-8',body}) : r.abort());
    await page.goto('http://review.test/');
    await page.evaluate(()=>refreshHistory());
    await page.click('.eds-rail-item[data-ws=review]');
    assert.equal(await page.isVisible('#ctxBaselineChip'),false);
    const pair=()=>page.evaluate(()=>window.pair());
    assert.deepEqual(await pair(),['c924744b','abcd1234']);
    await page.evaluate(()=>fixture(2,'modified'));
    assert.deepEqual(await pair(),['HEAD','__WORKDIR__']);
    await page.click('[data-preset=live]');
    await page.evaluate(()=>refreshHistory());
    assert.deepEqual(await pair(),['HEAD','__WORKDIR__']);
    async function checkOpening(id) {
      const frames=await page.evaluate(async id=>{
        const trigger=document.getElementById(id);
        const list=document.getElementById(id+'List');
        const samples=[];
        function sample(){
          if (
            !list.matches(':popover-open')
            || getComputedStyle(list).visibility==='hidden'
          ) return;
          const anchor=trigger.getBoundingClientRect();
          const rect=list.getBoundingClientRect();
          samples.push([rect.left,rect.top,
            Math.max(4,Math.min(anchor.left,innerWidth-rect.width-4)),
            Math.max(4,Math.min(anchor.bottom+4,innerHeight-rect.height-4))]);
        }
        trigger.click();
        sample();
        for(let i=0;i<3;i++){
          await new Promise(requestAnimationFrame);
          sample();
        }
        return samples;
      },id);
      assert.ok(frames.length>=2,id+' did not appear');
      for(const [x,y,left,top] of frames){
        assert.ok(Math.abs(x-left)<1 && Math.abs(y-top)<1,JSON.stringify(frames));
      }
    }
    await page.setViewportSize({width:760,height:350});
    await checkOpening('wsRevHeadSel');
    await page.keyboard.press('Escape');
    await page.setViewportSize({width:900,height:620});
    await checkOpening('wsRevHeadSel');
    await page.keyboard.press('Escape');
    await checkOpening('wsRevBaseSel');
    await page.keyboard.press('Escape');
    await page.click('#wsRevBaseSel');
    await page.waitForSelector('#wsRevBaseSelList:popover-open');
    const menu=page.locator('#wsRevBaseSelList');
    assert.deepEqual(
      await menu.locator('strong').allTextContents(),
      ['当前设计', '调整电源走线', '首次读取 PCB', 'v1'],
    );
    assert.equal(await menu.locator('[aria-pressed=true] strong').textContent(),'调整电源走线');
    await menu.getByText('首次读取 PCB').click();
    assert.deepEqual(await pair(),['c924744b','__WORKDIR__']);
    await page.click('#wsRevSwap');
    assert.deepEqual(await pair(),['__WORKDIR__','c924744b']);
    await page.click('[data-preset=recent]');
    assert.deepEqual(await pair(),['c924744b','abcd1234']);
    await page.evaluate(()=>window.deep());
    await page.waitForFunction(
      ()=>document.querySelector('#edsWsSubtitle').textContent.includes('0 项变更'),
    );
    assert.deepEqual(await pair(),['v1','HEAD']);
    await page.click('[data-preset=live]');
    await page.evaluate(()=>fixture(1,'modified'));
    assert.ok(await page.isDisabled('[data-preset=recent]'));
    assert.match(await page.innerText('#wsRevHeadSel'),/有未提交修改/);
    await page.evaluate(()=>fixture(1,'clean'));
    assert.match(await page.innerText('.ws-rev-stage-empty'),/暂无设计变更/);
    await page.evaluate(()=>fixture(0,'empty'));
    assert.match(await page.innerText('.ws-rev-stage-empty'),/尚未建立快照/);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
"""

