"""Read-only progressive gates and lane detail snapshots."""

import threading
import time
from dataclasses import replace

import pytest

from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.demo import demo_board_bytes
from eprjphys.server import board_studies, http_bridge
from eprjphys.server.result_pages import ResultPages
from eprjphys.solvers.decap_mounting import extract_mountings
from eprjphys.solvers.progressive_hooks import study_progress
from helpers.board_builders import coupon
from test_progressive_bridge_jobs import CANCEL, _drain, _progress, _request
from test_progressive_bridge_jobs import server as live_server

server = live_server


def inspect_token(server):
    return _request(server, "inspect?filename=demo.epro2", demo_board_bytes())["board_token"]


@pytest.mark.parametrize("kind", ["padcheck", "dfm"])
def test_real_paged_gates_match_sync_without_recomputing(server, kind, monkeypatch):
    token = inspect_token(server)
    req = dict(board_token=token, strict=True)
    if kind == "dfm":
        req["min_score"] = 99
    expected = _request(server, "gate/" + kind, req)
    started = _request(server, "gate/" + kind, dict(req, progressive=True, paged=True))
    assert [s["id"] for s in started["progress"]["stages"]] == [
        "gate_model",
        "gate_clearance",
        "gate_outline",
        "gate_routing",
        "gate_results",
    ]
    _, actual = _drain(server, started)
    assert actual["summary"] == expected["summary"]
    assert actual["passed"] == expected["passed"]
    assert actual["verdict"] == expected["verdict"]
    rows = list(actual["findings"])
    if len(expected["findings"]) > 100:
        assert len(rows) == 100
        monkeypatch.setattr(
            http_bridge,
            "run_padcheck" if kind == "padcheck" else "run_copper_dfm",
            lambda *a, **kw: pytest.fail("page triggered a second solve"),
        )
        for idx in range(1, (len(expected["findings"]) + 99) // 100):
            payload = dict(board_token=token, kind=kind, page_id=actual["page_id"], index=idx)
            rows += _request(server, "results/page", payload)["items"]
        _request(server, "results/page", dict(payload, index=-1), expected=400)
    assert rows == expected["findings"]


@pytest.mark.parametrize("name,kind", [("run_padcheck", "padcheck"), ("run_copper_dfm", "dfm")])
def test_cancel_while_geometry_check_is_running(server, monkeypatch, name, kind):
    token = inspect_token(server)
    entered = threading.Event()
    released = threading.Event()

    def run(*args, **kwargs):
        try:
            for i in range(1000):
                study_progress("gate_model", "测试", i, 1000)
                entered.set()
                time.sleep(0.005)
        finally:
            released.set()

    monkeypatch.setattr(http_bridge, name, run)
    start = _request(server, "gate/" + kind, dict(board_token=token, progressive=True, paged=True))
    job = start["job_id"]
    assert entered.wait(5)
    assert _request(server, CANCEL, {"job_id": job})["status"] == "cancelled"
    assert released.wait(2)
    assert _progress(server, job)["final_meta"] is None


def test_multi_lane_details_do_not_run_solver_again_or_pollute_legacy_cache(server, monkeypatch):
    token = inspect_token(server)
    calls = []
    lanes = [
        dict(
            nets=[f"CLK{n}"],
            verdict="PASS",
            insertion_loss_db=0.125,
            skew_ps=0,
            eye={"height_mv": n + 0.1},
            tdr={"z_ohm": [n, 2, 3]},
            sbr={"bits": [1, 0, 1]},
        )
        for n in range(3)
    ]

    def solve(*args, **kwargs):
        calls.append(1)
        return dict(lanes=lanes, skipped=[])

    monkeypatch.setattr(board_studies, "run_study", solve)
    req = dict(board_token=token, config={"spectrum": False})
    start = _request(server, "signal/channel", dict(req, lazy_lanes=True, progressive=True))
    _, resp = _drain(server, start)
    assert "lane_page_id" in resp
    assert all("tdr" not in row for row in resp["lanes"])
    for n in (2, 0, 1):
        page = dict(board_token=token, kind="channel", page_id=resp["lane_page_id"], index=n)
        assert _request(server, "results/page", page)["items"] == lanes[n]
    for wrong in [dict(index=-1), dict(kind="padcheck"), dict(page_id="unknown"), dict(index=3)]:
        _request(server, "results/page", {**page, **wrong}, expected=400)
    original = _request(server, "signal/channel", req)
    assert original["lanes"] == lanes and "lane_page_id" not in original
    assert len(calls) == 1
    _request(server, "cache/clear", dict(board_token=token))
    _request(server, "results/page", page, expected=400)


def test_page_cache_scopes_and_limits():
    cache = ResultPages(capacity=1, max_bytes=80)
    key = cache.save("a", "board", "channel", [[1, 2, 3]])
    for vault, token in [("b", "board"), ("a", "other")]:
        with pytest.raises(KeyError):
            cache.read(vault, token, "channel", key, 0)
    assert cache.save("a", "board", "channel", [list(range(1000))]) is None
    assert cache.read("a", "board", "channel", key, 0) == [1, 2, 3]
    with pytest.raises(KeyError):
        cache.read("a", "board", "channel", key, 0, session="another-client")
    cache.save("a", "board", "channel", [["test"]])
    with pytest.raises(KeyError):
        cache.read("a", "board", "channel", key, 0)


def test_independent_mounting_windows_match_serial():
    board = coupon()
    pairs = [
        (replace(board.pads[0], refdes=f"C{i}"), replace(board.pads[1], refdes=f"C{i}"))
        for i in range(26)
    ]
    z = {"S": 0, "G": 0.2, "P": 1.0}
    serial = extract_mountings(board, z, pairs)
    with performance_budget_scope(True, ratio=0.95):
        assert extract_mountings(board, z, pairs) == serial


@pytest.mark.browser
def test_browser_switches_lanes_pages_and_cancels_without_resolving():
    from test_physics_result_views import _run_browser_probe

    _run_browser_probe(r"""
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PW_MODULE);
const html = require('node:fs').readFileSync('jlc-extension/iframe/index.html', 'utf8');
(async () => {
  const channel = process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome';
  const browser = await chromium.launch({channel});
  const page = await browser.newPage({viewport:{width:1280,height:800}});
  const errors = [];
  page.on('pageerror', e=>errors.push(String(e)));
  page.setDefaultTimeout(5000);
  try {
    const anchor = "Router.register('signoff', {";
    // Install the fake before transport exports its immutable request binding.
    const fixture = html.replace('function createTransportModule() {', `
      $&
      bridgeRequest = (...args) => window.requestFixture(...args);
    `);
    await page.setContent(fixture.replace(anchor, `
      window.showGates = host => {host.innerHTML=renderGeometryGates();bindGeometryGates(host);};
    ` + anchor).replace('EngineController.init();', `
      state.boardToken = 'test';
      window.calls = [];
      PerformanceGuard.confirmBeforeSolve = async()=>({allowed:true,performanceMode:false});
      const lanes = ['PASS','FAIL'].map((verdict,i)=>({
        nets:['N'+i], verdict, insertion_loss_db:0.2, eye_height_mv:100, skew_ps:0,
      }));
      window.requestFixture = async (path, method, data)=>{
        window.calls.push([path,data]);
        const base = {ok:true,board_token:'test'};
        if (path.endsWith('/signal/channel')) return {...base, lanes, lane_page_id:'p1'};
        if (path.endsWith('/results/page')) {
          const {page_id,index,kind}=data;
          const items = kind === 'channel' ? {...lanes[index],eye:{height_mv:100},
            tdr:{time_ps:[0,1,2],z_ohm:[50,51,49]}} :
            [{code:'P2',severity:'warning',message:'<test> second row'}];
          return {...base,items,page_id,index};
        }
        if (path.endsWith('/gate/padcheck')) return {...base,passed:false,page_id:'g',
          findings:[{code:'P1',severity:'error',message:'first row'}],summary:{errors:1},
          findings_slice:{total:2},page_size:1};
        if (path.endsWith('/gate/dfm')) return {...base,progressive_job:true,job_id:'job1',
          progress:{state:'running',current_label_zh:'检查净距',percent:5}};
        if (path.includes('jobs/progress?')) return {ok:true,status:'running',seq:0,deltas:[],
          progress:{state:'running',current_label_zh:'检查净距',percent:36}};
        if (path.endsWith('cancel')) return {ok:true,status:'cancelled'};
        return {...base,items:[]};
      };
      document.body.innerHTML='<div id="lanes"></div><div id="gates"></div>';
      mountBoardStudies(document.getElementById('lanes'),['N0','N1']);
      window.showGates(document.getElementById('gates'));
    `));
    await page.click('#lanes summary');
    await page.click('[data-study=channel]');
    const title = '.si-lane-title';
    await page.waitForSelector(title);
    assert.deepEqual(await page.locator(title).allTextContents(),['N1']);
    await page.selectOption('[data-si-lane]','0');
    await page.waitForFunction(()=>document.querySelector('.si-lane-title')?.textContent==='N0');
    await page.selectOption('[data-si-lane]','1');
    assert.deepEqual(await page.locator(title).allTextContents(),['N1']);
    await page.click('[data-gate-run=padcheck]');
    await page.click('[data-gate-next]');
    await page.waitForFunction(()=>
      document.querySelector('[data-gate-list]').innerText.includes('<test> second row'));
    assert.equal(await page.locator('[data-gate-list] test').count(),0);
    await page.click('[data-gate-run=dfm]');
    await page.waitForFunction(()=>
      document.querySelector('[data-gate-bar]').innerText.includes('36%'));
    await page.click('[data-gate-bar] [data-prog-cancel]');
    await page.waitForFunction(()=>
      document.querySelector('[data-gate-status]').innerText.includes('已取消'));
    const calls = await page.evaluate(()=>window.calls);
    const requests = suffix => calls.filter(([p])=>p.endsWith(suffix)).map(([,d])=>d);
    assert.deepEqual(requests('results/page').map(d=>d.index),[1,0,1]);
    assert.deepEqual(requests('signal/channel').map(d=>d.lazy_lanes),[true]);
    assert.deepEqual(requests('gate/padcheck').map(d=>d.paged && d.progressive),[true]);
    assert.equal(requests('progress/cancel').length,1);
    assert.deepEqual(errors,[]);
  } catch(e) {
    console.error(errors, (await page.locator('body').innerText()).slice(-600));
    throw e;
  } finally {
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
""")
