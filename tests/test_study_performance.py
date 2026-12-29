"""Guard board-level work, coincident geometry, ordering and background job lifetime."""

import math
import random
import threading
import time
from dataclasses import replace

import pytest

from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import NetInfo, TraceSegment
from eprjphys.demo import demo_board_bytes
from eprjphys.server import board_studies as service
from eprjphys.solvers import board_studies, decap_mounting, si_crosstalk
from eprjphys.solvers.gnd_return import _auto_detect_decaps
from eprjphys.solvers.pdn_ic_target import evaluate_pdn_targets
from eprjphys.solvers.progressive_hooks import study_progress
from helpers.board_builders import coupon
from test_progressive_bridge_jobs import CANCEL, _drain, _progress, _request
from test_progressive_bridge_jobs import server as live_server

server = live_server


def test_only_targeted_mountings_are_solved_and_full_scan_reuses_subset(monkeypatch):
    b = coupon()
    b.nets["VDD"] = NetInfo("VDD", is_power=True)
    b.components.append(replace(b.components[0], refdes="C2"))
    b.pads.extend(
        replace(p, refdes="C2", net="VDD" if p.net == "VCC" else p.net) for p in b.pads[:2]
    )
    calls = []
    original = decap_mounting.extract_mounting

    def count(index, power, ground):
        calls.append(power.refdes)
        return original(index, power, ground)

    monkeypatch.setattr(decap_mounting, "extract_mounting", count)
    intent = PowerIntent(
        rails=[
            PowerRailIntent("VCC", 3.3, 1, load_refs=["U1"]),
            PowerRailIntent("VDD", 1.8, 1, load_refs=["missing"]),
        ]
    )
    with decap_mounting.MountingCache().scope(b):
        targeted = evaluate_pdn_targets(b, intent)
        assert calls == ["C1"]
        assert len(targeted["ics"]) == 1 and len(targeted["warnings"]) == 1
        full = _auto_detect_decaps(b, "GND", ["S", "G", "P"], intent=intent)
        assert len(full) == 2 and calls == ["C1", "C2"]
        assert evaluate_pdn_targets(b, intent) == targeted
        assert calls == ["C1", "C2"]


def test_crosstalk_filter_is_conservative_for_reversed_and_oblique_segments(monkeypatch):
    b = coupon()
    rng = random.Random(527)
    b.traces.clear()
    for k in range(96):
        start = rng.uniform(0, 5), rng.uniform(0, 5)
        theta = rng.choice([0, math.pi, math.pi / 4, math.acos(0.996), rng.random()])
        end = start[0] + 4 * math.cos(theta), start[1] + 4 * math.sin(theta)
        b.traces.append(TraceSegment("N" + str(k), rng.choice(["S", "G"]), start, end, 0.13))
    nets = [t.net for t in b.traces]
    actual = si_crosstalk.scan_crosstalk(b, nets, refine=False, top_n=10000)

    def reference(self, i, mate, radius):
        return sorted(
            j
            for j in self.tree.query(self.lines[i], predicate="dwithin", distance=radius)
            if self.net[j] not in (self.net[i], mate)
        )

    monkeypatch.setattr(si_crosstalk._Neighbors, "query", reference)
    assert actual["count"] and actual == si_crosstalk.scan_crosstalk(
        b, nets, refine=False, top_n=10000
    )


def test_readiness_work_is_opt_out_and_cache_is_separate(server, monkeypatch):
    token = _request(server, "inspect?filename=demo.epro2", demo_board_bytes())["board_token"]
    audits = []
    monkeypatch.setattr(service, "run_layout_audit", lambda *a, **kw: audits.append(1) or {})
    req = dict(board_token=token, config={"category": "all", "include_layout": False})
    quick = _request(server, "board/readiness", req)
    assert "layout_audit" not in quick and not audits
    original = _request(server, "board/readiness", dict(req, config={"category": "all"}))
    assert "layout_audit" in original and audits == [1]
    assert quick["items"] == original["items"]
    assert _request(server, "board/readiness", req)["cache"]["hit"]


@pytest.mark.parametrize(
    "path,key",
    [
        ("power/pdntarget", "ics"),
        ("signal/xtalk", "segments"),
        ("signal/exposure", "proximity"),
        ("board/hazards", "links"),
        ("signal/channel", "lanes"),
        ("signal/waveform", "lanes"),
        ("signal/fabband", "single_ended"),
        ("signal/netlist", "fidelity"),
    ],
)
def test_progressive_study_reuses_synchronous_result(server, path, key):
    token = _request(server, "inspect?filename=demo.epro2", demo_board_bytes())["board_token"]
    req = dict(board_token=token, config={"points": 129, "spectrum": False})
    start = _request(server, path, dict(req, progressive=True))
    _, data = _drain(server, start)
    assert data["ok"] and key in data
    cached = _request(server, path, req)
    assert cached["cache"]["hit"] and cached[key] == data[key]


@pytest.mark.parametrize("nets", [["USB_D+_PA12", "USB_D-_PA11"], ["OSC_IN"]])
def test_progressive_exposure_on_selected_demo_nets(server, nets):
    token = _request(server, "inspect?filename=demo.epro2", demo_board_bytes())["board_token"]
    req = dict(board_token=token, progressive=True, config={"nets": nets, "spectrum": False})
    _, data = _drain(server, _request(server, "signal/exposure", req))
    assert data["ok"] and "proximity" in data and "segments" in data


def test_study_cancel_releases_solver_and_cannot_publish_or_cache_partial_result(
    server, monkeypatch
):
    token = _request(server, "inspect?filename=demo.epro2", demo_board_bytes())["board_token"]
    entered, released = threading.Event(), threading.Event()

    def delayed(*args, **kwargs):
        try:
            for i in range(1, 500):
                study_progress("study_solve", "test", i, 500)
                entered.set()
                time.sleep(0.01)
        finally:
            released.set()

    req = dict(board_token=token, config={"nets": ["CLK"]})
    with monkeypatch.context() as m:
        m.setattr(service, "run_study", delayed)
        job = _request(server, "signal/xtalk", dict(req, progressive=True))["job_id"]
        assert entered.wait(8)
        assert _progress(server, job)["progress"]["current_stage_id"] == "study_solve"
        assert _request(server, CANCEL, {"job_id": job})["status"] == "cancelled"
        assert released.wait(2)
        assert _progress(server, job)["final_meta"] is None
    assert not _request(server, "signal/xtalk", req)["cache"]["hit"]


def test_channel_workers_preserve_selection_order_for_uneven_batches(monkeypatch):
    from types import SimpleNamespace

    # Vary lane cost and worker finish order. No worker should get only pairs.
    lanes = [
        SimpleNamespace(nets=(str(i),), sections=[1] * (i % 8), modes=[[1]]) for i in range(31)
    ]
    calls = []

    class Executor:
        def __init__(self, **options):
            pass

        def plan(self, count, work):
            return SimpleNamespace(backend="process", workers=6)

        def map_batches(self, fn, options, items, *, work_size, on_batch_done):
            results = []
            for i in reversed(range(6)):
                batch = items[i * len(items) // 6 : (i + 1) * len(items) // 6]
                calls.append(len(batch))
                values = fn(options, batch)
                on_batch_done(batch, values)
                results.append(values)
            return results

    monkeypatch.setattr(board_studies, "ParallelSweepExecutor", Executor)
    monkeypatch.setattr(board_studies, "current_performance_budget", lambda: True)
    monkeypatch.setattr(
        board_studies, "analyze_channel", lambda lane, profile, **cfg: (lane.nets, profile)
    )
    profiles = list(range(len(lanes)))
    actual = board_studies._solve_channels(lanes, profiles, {"spectrum": False})
    assert calls == [6, 5, 5, 5, 5, 5]
    assert actual == [(lane.nets, i) for i, lane in enumerate(lanes)]


def test_empty_or_unrouted_selection_does_not_build_reference_planes(monkeypatch):
    from types import SimpleNamespace

    from eprjphys.solvers import si_route

    b = coupon()
    report = SimpleNamespace(scanned_nets=["N"], diff_pair_checks=[], include_soldermask=True)
    instances = []
    monkeypatch.setattr(si_route, "ReferenceCuts", lambda _: instances.append(1) or object())
    with pytest.raises(ValueError, match="No routed segments for N"):
        si_route.build_lane(b, ("N",))
    assert not instances
    monkeypatch.setattr(board_studies, "ReferenceCuts", lambda _: instances.append(1) or object())
    monkeypatch.setattr(board_studies, "topology_edges", lambda _: [])
    monkeypatch.setattr(board_studies, "build_lane", lambda *args, **kw: kw["references"])
    assert board_studies._lanes(b, report, {})[0] == [None]
    assert not instances
    report.scanned_nets = ["N", "P", "D", "E"]
    report.diff_pair_checks = [
        SimpleNamespace(pos_net="P", neg_net="N"),
        SimpleNamespace(pos_net="D", neg_net="E"),
    ]
    assert board_studies._lanes(b, report, {})[0] == [None, None]
    assert not instances
    for i, net in enumerate(report.scanned_nets):
        b.traces.append(TraceSegment(net, "S", (1, i + 1), (3, i + 1), 0.2))
    first, second = board_studies._lanes(b, report, {})[0]
    assert len(instances) == 1 and first is second and first is not None
