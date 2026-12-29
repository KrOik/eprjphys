"""Regression tests for exact geometry, split requests and cooperative cancellation."""

import threading
import time

import numpy as np
import pytest
import shapely as shp

from eprjphys.core.ir import CopperPolygon, TraceSegment, Via
from eprjphys.demo import demo_board_bytes
from eprjphys.patching import stitch_planner as planner
from eprjphys.pipeline import run_remedy_stitch
from eprjphys.solvers.geodesic_2d import exact_edt_mm
from eprjphys.solvers.stitch_coverage import CopperScene
from test_four_step_stitch_planner import board4, box
from test_progressive_bridge_jobs import (
    CANCEL,
    FOREIGN,
    _drain,
    _progress,
    _request,
)
from test_progressive_bridge_jobs import (
    server as live_server,
)

server = live_server


def test_raster_matches_full_geometry_and_brute_force_edt():
    b = board4()
    b.traces = [
        TraceSegment("VCC", "Top", (1.1, 1.1), (14.2, 4.4), 0.21),
        TraceSegment("VCC", "Bottom", (7.1, 1.5), (7.1, 9.5), 0.22),
        TraceSegment("SIG", "Top", (1.3, 6.9), (10.6, 1.7), 0.19),
    ]
    b.vias.append(Via("VCC", 2, 2, 0.25, 0.45, "Top", "Bottom"))
    scene = CopperScene(b, pixel_mm=0.15)
    place = planner._Placement(scene, "power")
    grid = scene.grid
    xx, yy = grid.xy(np.arange(grid.shape[0])[:, None], np.arange(grid.shape[1]))
    for net in ("VCC", "GND", "SIG", "other"):
        obstacles = [g for g, owner, _, hard in place.solids if hard or owner != net]
        free = ~shp.contains_xy(shp.GeometryCollection(obstacles), xx, yy)
        depth = exact_edt_mm(free, grid.pixel_mm)
        bound = min(place.via_keepout_radius(s) for s in place.sizes) - np.sqrt(2) * 0.0254 / 2
        np.testing.assert_array_equal(place.clearance_mask(net), depth >= bound)
        coords = np.argwhere(~free)
        for rc in np.argwhere(free)[::100]:
            expected = np.sqrt(((coords - rc) ** 2).sum(axis=1).min()) * grid.pixel_mm
            assert depth[tuple(rc)] == expected


def test_virtual_stage_reuses_only_unchanged_geometry():
    b = board4()
    scene = CopperScene(b)
    patches = planner.plan_pad_vias(b).patches
    result = planner.append_stitch_batch(b, patches)
    assert len(result.vias) == len(patches) and not b.traces and not b.vias
    replay = scene.after_stitch(result)
    fresh = CopperScene(result)
    assert replay.connected == fresh.connected
    assert replay.grid == fresh.grid
    for key in replay.fill:
        np.testing.assert_array_equal(replay.distances(key), fresh.distances(key))


def test_power_scope_and_standalone_review(monkeypatch):
    b = board4()
    b.polygons.extend(CopperPolygon("$16N5469", n, box(2, 2)) for n in ("A", "B"))
    b.vias = [Via(n, x, 9, 0.3, 0.6, "Top", "Bottom") for n, x in (("VCC", 1), ("GND", 14))]
    previews = []
    plan = run_remedy_stitch(
        b, steps=["pad", "power"], power_scope="power", capture_preview=previews.append
    )
    assert plan["power_nets"] == ["VCC"] and "physics" not in plan
    selected = run_remedy_stitch(b, steps=["power"], power_scope="power", nets=["$16N5469"])
    assert selected["power_nets"] == ["$16N5469"]
    assert len(b.vias) == 2

    def no_replan(*args, **kwargs):
        pytest.fail("an assessment must not trigger a second plan")

    monkeypatch.setattr(planner, "plan_four_step_stitch", no_replan)
    result = run_remedy_stitch(b, review_preview=previews[0], with_physics=True)
    assert result["physics"]["delta_l_mount_nh"] > 0
    assert len(b.vias) == 2


def test_split_bridge_preview_coverage_map_and_review(server):
    token = _request(server, "inspect?filename=demo.epro2", demo_board_bytes())["board_token"]
    params = dict(board_token=token, pixel_mm=0.2, progressive=True)
    start = _request(server, "stitch/plan", dict(params, steps=["return"]))
    assert [s["id"] for s in start["progress"]["stages"]] == [
        "stitch_init",
        "stitch_return",
        "stitch_finish",
    ]
    _, plan = _drain(server, start)
    assert plan["preview_id"] and "physics" not in plan and "maps" not in plan
    assert plan["steps_mask"] == 4
    _, coverage = _drain(
        server,
        _request(server, "stitch/coverage", dict(params, lazy_maps=True, include_fields=True)),
    )
    assert "data" not in coverage["maps"][0]
    sync = _request(server, "stitch/coverage", dict(params, progressive=False, include_fields=True))
    assert coverage["layers"] == sync["layers"] and coverage["targets"] == sync["targets"]
    for layer in coverage["maps"][:2]:
        page = _request(
            server,
            "stitch/map",
            dict(board_token=token, map_id=coverage["map_id"], index=layer["index"]),
        )
        assert page["data"] == sync["maps"][layer["index"]]["data"]
    for mode, stage in (("pour", "stitch_pours"), ("return", "stitch_vias")):
        partial = _request(server, "stitch/coverage", dict(params, coverage_scope=mode))
        assert [s["id"] for s in partial["progress"]["stages"]] == [
            "stitch_init",
            stage,
            "stitch_finish",
        ]
        _, section = _drain(server, partial)
        assert section["layers"] == (sync["layers"] if mode == "pour" else [])
        assert section["targets"] == (sync["targets"] if mode == "return" else [])
    review = _request(server, "stitch/evaluate", dict(params, preview_id=plan["preview_id"]))
    _, physics = _drain(server, review)
    assert "physics" in physics and "patches" not in physics
    _request(server, "stitch/evaluate", dict(params, preview_id="expired"), expected=400)


def test_live_stitch_cancel_releases_worker_and_blocks_stale_results(server, monkeypatch):
    token = _request(server, "inspect?filename=demo.epro2", demo_board_bytes())["board_token"]
    entered, exited = threading.Event(), threading.Event()

    def stalled(*args, **kwargs):
        entered.set()
        try:
            for i in range(2000):
                planner.advance("return", "正在搜索地孔", i, 2000)
                time.sleep(0.005)
        finally:
            exited.set()

    monkeypatch.setattr(planner, "plan_return_vias", stalled)
    job = _request(
        server, "stitch/plan", dict(board_token=token, progressive=True, steps=["return"])
    )["job_id"]
    assert entered.wait(10)
    _progress(server, job, key=FOREIGN, expected=404)
    page = _progress(server, job)
    assert page["progress"]["current_stage_id"] == "stitch_return"
    assert 0 < page["progress"]["percent"] < 100
    assert _request(server, CANCEL, {"job_id": job})["status"] == "cancelled"
    assert exited.wait(2)
    final = _progress(server, job)
    assert final["status"] == "cancelled" and final["final_meta"] is None
    assert not final["deltas"]


@pytest.mark.browser
def test_stitch_browser_split_cancel_and_invalidation():
    from test_physics_result_views import _run_browser_probe

    _run_browser_probe(r"""
const assert = require('node:assert/strict');
const {chromium} = require(process.env.PW_MODULE);
const html = require('node:fs').readFileSync('jlc-extension/iframe/index.html', 'utf8');
(async () => {
  const channel = process.env.EPRJPHYS_PLAYWRIGHT_CHANNEL || 'chrome';
  const browser = await chromium.launch({channel});
  try {
    const page = await browser.newPage({viewport:{width:1280,height:800}});
    const errors = [];
    page.on('pageerror', e=>errors.push(String(e)));
    page.setDefaultTimeout(5000);
    // Bind the transport fixture before the module exports its immutable API.
    const fixture = html.replace('function createTransportModule() {',
      '$& bridgeRequest = (...args) => window.requestFixture(...args);');
    assert.notEqual(fixture, html);
    await page.setContent(fixture.replace('EngineController.init();', `
      state.boardToken = 'test';
      PhysicsPanel.sync();
      window.calls = [];
      PerformanceGuard.confirmBeforeSolve = async()=>({allowed:true,performanceMode:false});
      window.requestFixture = async (path, method, data)=>{
        window.calls.push([path, data]);
        const base = {ok:true, board_token:'test'};
        if (path.endsWith('/plan')) return {...base, preview_id:'p1',
          patch_count:1,patches:[],blocked:[],steps:{return:1}};
        if (path.endsWith('/evaluate')) return {...base, physics:{delta_l_mount_nh:0.14}};
        if (path.endsWith('/coverage')) return {...base,progressive_job:true,
          job_id:'job1',progress:{state:'running',current_label_zh:'核对覆盖',percent:5}};
        if (path.includes('jobs/progress?')) return {ok:true,status:'running',seq:0,deltas:[],
          progress:{state:'running',current_label_zh:'核对覆盖',percent:36}};
        if (path.endsWith('cancel')) return {ok:true,status:'cancelled'};
        return base;
      };
    `));
    await page.click('#btnStitchToggle');
    await page.click('#btnStitchPlan');
    await page.waitForFunction(()=>!document.getElementById('btnStitchEvaluate').disabled);
    assert.equal(await page.locator('#btnStitchApply').isDisabled(),true);
    const first = await page.evaluate(()=>window.calls.filter(([p])=>p.includes('stitch')));
    assert.equal(first.length,1);
    assert.equal(first[0][0],'/api/v1/stitch/plan');
    assert.equal(first[0][1].with_physics,false);
    assert.equal(first[0][1].progressive,true);
    assert.deepEqual(first[0][1].steps,['return']);
    await page.selectOption('#stitchCoverageScope','pour');
    assert.equal(await page.locator('#btnStitchEvaluate').isDisabled(),false);
    await page.click('#btnStitchEvaluate');
    await page.waitForFunction(()=>
      document.querySelector('#stitchStatus').innerText.includes('0.14'));
    assert.equal(await page.evaluate(()=>
      window.calls.find(([p])=>p.endsWith('/evaluate'))[1].preview_id),'p1');
    await page.click('#btnStitchScan');
    await page.waitForFunction(()=>
      document.querySelector('#stitchProgress').innerText.includes('36%'));
    await page.click('#stitchProgress [data-prog-cancel]');
    await page.waitForFunction(()=>
      document.querySelector('#stitchStatus').innerText.includes('已取消'));
    assert.equal(await page.evaluate(()=>
      window.calls.filter(([p])=>p.endsWith('/cancel')).length),1);
    assert.equal(await page.locator('#btnStitchEvaluate').isDisabled(),false);
    await page.click('#btnStitchAll');
    assert.equal(await page.locator('[data-stitch-step]:checked').count(),4);
    await page.fill('#stitchReturn','1.2');
    assert.equal(await page.locator('#btnStitchEvaluate').isDisabled(),true);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exit(1);});
""")


def test_hotspot_baseline_reused_without_retaining_grids(monkeypatch):
    from types import SimpleNamespace

    from eprjphys import pipeline

    calls = []

    def solve(board, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            source_refs=["U0"],
            sink_refs=["U1"],
            current_a=1.0,
            voltage_v=1.8,
            sink_currents=None,
            sink_weights=None,
            ir_result=SimpleNamespace(
                max_ir_drop_v=0.005 if board.vias else 0.010,
                hotspots=[],
                skipped_sinks=[],
            ),
            via_report=SimpleNamespace(max_utilization=0.6, assessments=[]),
        )

    monkeypatch.setattr(pipeline, "run_board_analysis", solve)
    b = board4()
    previews = []
    plan = run_remedy_stitch(b, steps=["power"], use_hotspots=True, capture_preview=previews.append)
    assert len(calls) == 1 and "physics" not in plan
    assert not hasattr(previews[0].baselines["VCC"], "ir_result")
    review = run_remedy_stitch(b, with_physics=True, review_preview=previews[0])
    assert len(calls) == 2 and calls[1]["source_refs"] == ["U0"]
    assert review["physics"]["power"][0]["delta_v_drop_mv"] == 5.0


def test_parallel_pour_fields_and_plan_match_serial(monkeypatch):
    from types import SimpleNamespace

    from eprjphys.solvers import stitch_coverage as coverage

    b = board4()
    for i in range(4):
        for layer in ("A", "B"):
            b.polygons.append(CopperPolygon(f"VCC{i}", layer, box(1 + i, 2)))
    serial = planner.plan_four_step_stitch(b, steps=["power"])
    monkeypatch.setattr(
        coverage,
        "current_performance_budget",
        lambda: SimpleNamespace(cpu_threads=4, available_ram_mb=3000),
    )
    parallel = planner.plan_four_step_stitch(b, steps=["power"])
    assert parallel.patches == serial.patches and parallel.blocked == serial.blocked
