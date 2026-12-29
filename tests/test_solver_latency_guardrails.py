"""End-to-end latency sentinels on the bundled Demo, independent of private boards.

Wall times include generous headroom for slow CI. Work counts also catch regressions
on fast hosts, where rebuilding every operator can still finish inside the budget.
"""

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import wraps
from http.client import HTTPConnection
from threading import Event, Thread
from time import perf_counter

import numpy as np
import pytest
import shapely
from scipy.sparse import csr_matrix, issparse
from threadpoolctl import threadpool_info, threadpool_limits

from eprjphys.adapters import load_board
from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.demo import demo_board_path
from eprjphys.orchestration.integrity import run_integrity
from eprjphys.server import thermal_study
from eprjphys.server.bridge import heatmaps
from eprjphys.server.bridge.cache import CachedBoardEntry
from eprjphys.server.bridge.common import SolveSemaphore
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers import cut_cell_2d, gnd_return, pdn_ac, switcher_noise, thermal_25d
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.parallel_pool import ParallelSweepExecutor
from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel


@pytest.fixture(scope="module")
def demo():
    return load_board(demo_board_path())


@contextmanager
def _budget(stage, seconds):
    start = perf_counter()
    yield
    elapsed = perf_counter() - start
    assert elapsed < seconds, f"{stage} took {elapsed:.2f}s (limit {seconds}s)"


def _count(monkeypatch, module, name, calls):
    original = getattr(module, name)

    @wraps(original)
    def measured(*args, **kwargs):
        calls[name] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, measured)


def test_default_ground_return_reuses_mesh_and_patterns(demo, monkeypatch):
    calls = Counter()
    for name in ("_build_gnd_mesh", "_build_frequency_pattern"):
        _count(monkeypatch, gnd_return, name, calls)
    with _budget("default ground sweep", 25):
        result = gnd_return.solve_gnd_return_noise_scan(demo)
    assert result.active_gnd_cells > 0 and result.aggressors and result.transfer_z_curves
    assert len(result.frequencies_hz) >= gnd_return.GndReturnScanConfig().n_points
    # Permit one connectivity refinement and separate DC and AC topologies.
    assert 1 <= calls["_build_gnd_mesh"] <= 2
    assert 1 <= calls["_build_frequency_pattern"] <= 4


def test_batched_layout_ignores_collapsed_hole_edges():
    # A narrow hole can become A-B-A after repeated-point removal on Demo.
    # It has zero area, but stamping its edges changes the condensed operator.
    poly = shapely.from_wkt("POLYGON ((0 0,1 0,0 1,0 0),(0.1 0.1,0.2 0.2,0.1 0.1))")
    layout = cut_cell_2d._Layout(
        {(0, 0): [poly]}, np.zeros((1, 1), bool), np.array([[-1]]), 0, 0, 1, 1, 1e-9
    )
    p, q, side = layout.piece_edges[0]
    starts, ends = cut_cell_2d._ring_edges(poly)
    np.testing.assert_array_equal(p, starts)
    np.testing.assert_array_equal(q, ends)
    np.testing.assert_array_equal(side, [2, -1, 0])


def test_cut_cells_and_coupled_thermal_reuse(demo, monkeypatch):
    owner = CachedDiscretization(demo, 0.5, 500_000)
    batch_sizes = []
    original = cut_cell_2d._open_faces

    def observe(p, *args):
        batch_sizes.append(len(p))
        return original(p, *args)

    monkeypatch.setattr(cut_cell_2d, "_open_faces", observe)
    models = []
    lookup = owner.get_or_build_thermal_model

    def cached(key, build):
        model, lock = lookup(key, build)
        models.append(model)
        return model, lock

    monkeypatch.setattr(owner, "get_or_build_thermal_model", cached)

    def solve(amps):
        return thermal_25d.solve_coupled_electro_thermal_from_board(
            demo,
            "3V3",
            source_refs=["LDO1"],
            sink_refs=["U1"],
            total_current_a=amps,
            dx_mm=0.5,
            dy_mm=0.5,
            discretization=grid,
        )

    with _budget("cut mesh and two coupled loads", 30):
        grid = owner.power_grid("3V3", True)
        assert grid.use_cut_cells
        low = solve(0.1)
        high = solve(0.2)
    assert sum(batch_sizes) > 4 * len(batch_sizes)
    assert len(models) == 2 and models[0] is models[1]
    assert low.converged and high.converged
    assert high.final_ir_result.max_ir_drop_v > low.final_ir_result.max_ir_drop_v > 0
    assert high.joule_power_w > low.joule_power_w > 0
    assert high.peak_temp_c > low.peak_temp_c


def test_default_heat_source_check_runs_one_grid(demo, monkeypatch):
    calls = Counter()
    _count(monkeypatch, thermal_study, "_thermal_trial", calls)
    with _budget("default heat-source check", 30):
        result = thermal_study.thermal_trial(
            demo,
            {"devices": [{"refdes": "U1", "dissipation_w": 0.05}]},
            lambda dx: CachedDiscretization(demo, dx, 500_000),
        )
    assert calls["_thermal_trial"] == len(result["mesh_history"]) == 1
    assert result["mesh_converged"] is None
    assert result["peak_temp_c"] > 25 and result["boundary_converged"]


def test_zprofile_sweeps_anchors_and_computes_step(demo, monkeypatch):
    calls = Counter()
    for name in (
        "_stamp_port_branches",
        "_build_ac_assembly_pattern",
        "_solve_anchor",
        "step_response",
    ):
        _count(monkeypatch, pdn_ac, name, calls)
    with _budget("PDN impedance and step", 25):
        result = run_integrity(
            demo,
            "zprofile",
            config=dict(
                net="3V3",
                source_ref="LDO1",
                load_ref="U1",
                voltage_v=3.3,
                current_a=0.1,
                step_a=0.05,
                slew_a_per_us=1,
            ),
        )
    (profile,) = result["profiles"]
    z = np.asarray(profile["z_ohm"])
    assert len(z) == len(profile["frequency_hz"]) and np.all(np.isfinite(z) & (z > 0))
    assert 1 <= calls["_build_ac_assembly_pattern"] == calls["_stamp_port_branches"] <= 2
    assert 1 < calls["_solve_anchor"] < len(z) // 2
    assert calls["step_response"] == 1
    wave = profile["transient"]["full"]["voltage_mv"]
    assert np.isfinite(wave).all() and np.ptp(wave) > 0


def test_large_distributed_contacts_have_linear_storage():
    sizes = []
    for n in (256, 1024):
        source = np.full((n, 1), 1 / n)
        contact = np.full((1, n), -1 / (n - 1))
        contact[0, 0] = 1
        rhs, stamp = pdn_ac._stamp_port_branches(source, np.array([50.0]), csr_matrix(contact))
        assert issparse(stamp) and stamp.shape == (n + 2, n + 2)
        assert rhs.shape == (n + 2, 1)
        assert stamp[:n, :n].nnz == 0
        assert stamp[n:, :n].nnz == 2 * n
        sizes.append(stamp.nnz)
    assert sizes[1] <= 4 * sizes[0]


# Demo has an LDO. Drive its routed supply with a test waveform to exercise the
# switcher model without relying on a heuristic switch-node classification.
def _noise_config():
    return dict(switchers=[dict(net="3V3")], victims=["USB_D+_PA12"])


def test_crosstalk_indexes_layers_and_deduplicates_sections(demo, monkeypatch):
    queries, sections, solved = [], [], []
    tree = switcher_noise.STRtree
    geometry = switcher_noise._section_geometry
    section = switcher_noise.cross_section

    class ObservedTree(tree):
        def query_nearest(self, paths, **kwargs):
            queries.append(len(paths))
            return super().query_nearest(paths, **kwargs)

    def measure(*args):
        result = geometry(*args)
        sections.append(result[0])
        return result

    def solve(*args):
        solved.append(args)
        return section(*args)

    monkeypatch.setattr(switcher_noise, "STRtree", ObservedTree)
    monkeypatch.setattr(switcher_noise, "_section_geometry", measure)
    monkeypatch.setattr(switcher_noise, "cross_section", solve)
    with _budget("switcher coupling", 35):
        result = run_integrity(demo, "crosstalk", config=_noise_config())
    victim = result["noise"]["sources"][0]["victims"][0]
    assert 0 < len(queries) <= len(demo.copper_layers()) and min(queries) > 1
    assert len(sections) == len(victim["segments"]) > len(set(sections)) > 0
    assert Counter(solved) == Counter(set(sections))
    assert np.isfinite(victim["high"]["full"]["peak_mv"])


@pytest.fixture
def bridge(tmp_path, monkeypatch, demo):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    server = create_bridge_server(
        host="127.0.0.1", port=0, quiet=True, cache_dir=tmp_path / "cache"
    )
    server.solve_semaphore = SolveSemaphore(1)
    loop = Thread(target=server.serve_forever, daemon=True)
    loop.start()

    def post(path, body, request_id=None):
        headers = {"Content-Type": "application/json", "X-EprjPhys-Client-Id": "latency"}
        if request_id:
            headers["X-Request-Id"] = request_id
        conn = HTTPConnection(*server.server_address[:2], timeout=30)
        try:
            conn.request("POST", "/api/v1/" + path, json.dumps(body), headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    try:
        # The panel opens on an already parsed board. Avoid unrelated workspace export.
        entry = CachedBoardEntry(
            "demo", demo_board_path().name, demo, draft_power_intent_from_board(demo)
        )
        server.board_cache.put(entry)
        yield server, post, {"board_token": entry.board_token}
    finally:
        server.shutdown()
        loop.join(timeout=5)
        server.server_close()


@pytest.mark.integration
def test_default_autofill_bypasses_occupied_solve_semaphore(bridge):
    server, post, board = bridge
    server.scheduler.capacity = 1
    release, started = Event(), Event()
    with ThreadPoolExecutor(max_workers=2) as pool, server.solve_semaphore:
        busy = pool.submit(
            server.scheduler.run, "a", "heavy", lambda: (started.set(), release.wait(15))
        )
        try:
            assert started.wait(5)
            for path, data in [
                ("integrity", dict(board, action="autofill")),
                ("board/thermal", dict(board, catalog=True)),
                ("gnd-return/identify", dict(board, preview=True)),
            ]:
                status, result = pool.submit(post, path, data).result(timeout=5)
                assert status == 200 and result["ok"]
                assert not busy.done()
        finally:
            release.set()


@pytest.mark.integration
def test_interactive_preview_and_cancel_during_live_solve(bridge, monkeypatch):
    server, post, board = bridge
    # Allow two requests through the scheduler, but only one heavy computation.
    server.scheduler.capacity = 2
    entered, interrupted = Event(), Event()
    check = switcher_noise.check_solver_cancelled

    def checkpoint():
        # Synchronize at a real solver checkpoint. Only the original cancellation
        # check may interrupt the solve, even if the HTTP caller already returned.
        if not entered.is_set():
            signal = current_cancel.get()
            assert signal is not None
            entered.set()
            assert signal.wait(15)
            try:
                check()
            except SolverWorkerError as exc:
                if exc.error_code == "CANCELLED":
                    interrupted.set()
                raise
        check()

    monkeypatch.setattr(switcher_noise, "check_solver_cancelled", checkpoint)
    args = dict(board, action="crosstalk", config=_noise_config())
    with ThreadPoolExecutor(max_workers=2) as pool:
        job = pool.submit(post, "integrity", args, "solve-latency")
        assert entered.wait(8)
        try:
            assert not server.solve_semaphore.acquire(blocking=False)
            preview = pool.submit(
                post, "integrity", dict(board, action="autofill", performance_mode=True)
            )
            assert preview.result(timeout=5)[0] == 200
            assert not job.done()
        finally:
            status, reply = post("jobs/cancel", {"request_id": "solve-latency"})
        assert status == 200 and reply["matched"]
        assert interrupted.wait(3)
        status, reply = job.result(timeout=3)
        assert status == 409 and reply["error_code"] == "CANCELLED"
        assert server.solve_semaphore.acquire(timeout=2)
        server.solve_semaphore.release()


@pytest.mark.integration
def test_repeated_frontend_impedance_rules_hit_bridge_cache(bridge, monkeypatch):
    _, post, board = bridge
    scans = []
    scan = heatmaps.scan_board_impedance

    @wraps(scan)
    def observe(*args, **kwargs):
        scans.append((kwargs.get("dp_target_ohm"), kwargs.get("default_er")))
        return scan(*args, **kwargs)

    monkeypatch.setattr(heatmaps, "scan_board_impedance", observe)
    args = dict(board, rule_overrides=dict(dp_target_ohm=90, default_er=4.5))
    cold_status, cold = post("impedance", args)
    warm_status, warm = post("impedance", args)
    assert cold_status == warm_status == 200
    assert not cold["cache_hit"] and warm["cache_hit"]
    assert cold["single_ended_checks"] == warm["single_ended_checks"] != []
    assert scans == [(90, 4.5)]


@pytest.mark.parametrize("fail", [False, True])
def test_low_memory_serial_fallback_limits_and_restores_blas(fail):
    executor = ParallelSweepExecutor(thread_threshold=1)
    executor.cpu_threads = 4
    executor.available_mb = 1
    plan = executor.plan(4, 500)
    assert (plan.backend, plan.workers, plan.blas_threads) == ("serial", 1, 1)

    def threads():
        return [p["num_threads"] for p in threadpool_info() if p["user_api"] == "blas"]

    def batch(_, items):
        assert set(threads()) == {1}
        if fail:
            raise RuntimeError("aborted sweep")
        return items

    with threadpool_limits(4, user_api="blas"):
        before = threads()
        if fail:
            with pytest.raises(RuntimeError, match="aborted sweep"):
                executor.map_batches(batch, None, range(4), work_size=500)
        else:
            assert executor.map_batches(batch, None, range(4), work_size=500) == [[0, 1, 2, 3]]
        assert threads() == before
