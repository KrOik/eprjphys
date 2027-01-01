"""Real spawned workers, full complex fields, and cross-request operator reuse."""

from __future__ import annotations

import gc
import io
import os
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from multiprocessing.shared_memory import SharedMemory
from statistics import median
from unittest.mock import patch

import numpy as np
import pytest
from scipy.sparse import csc_matrix, csr_matrix

from eprjphys.core import performance_mode as perf
from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.ir import CopperPolygon
from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker
from eprjphys.demo import demo_board_bytes
from eprjphys.pipeline import run_board_analysis
from eprjphys.server.http_bridge import BoardCache, CachedBoardEntry, create_bridge_server
from eprjphys.solvers import gnd_return as gnd
from eprjphys.solvers import pdn_ac, worker_frame, worker_runner
from eprjphys.solvers.dc_ir_25d import TerminalSpec
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.parallel_pool import ParallelSweepExecutor, SharedArrayBundle
from eprjphys.solvers.pdn_network import _contact
from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel
from test_field_studies import board_case, scan_config
from test_large_project_performance_mode import _post_bytes, _post_json
from test_worker_coordinator_dag import _make_mini_board, _write_test_plugin_module


def test_performance_sweeps_restore_blas_after_last_exit(budget):
    from threadpoolctl import threadpool_info

    from eprjphys.solvers.parallel_pool import sweep_threads

    def counts():
        return [p["num_threads"] for p in threadpool_info() if p["user_api"] == "blas"]

    before = counts()
    first, second = sweep_threads.limit(), sweep_threads.limit()
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)
    try:
        assert counts() == [1] * len(before)
    finally:
        second.__exit__(None, None, None)
    assert counts() == before


@pytest.fixture(autouse=True)
def _use_isolated_home(isolated_home, monkeypatch):
    monkeypatch.setenv("DO_NOT_TRACK", "1")


@pytest.fixture(scope="module", autouse=True)
def close_resident_pool():
    yield
    ParallelSweepExecutor.shutdown()


@pytest.fixture
def budget(monkeypatch):
    config = replace(perf.compute_performance_budget(), cpu_threads=2, available_ram_mb=2048)
    monkeypatch.setattr(perf, "compute_performance_budget", lambda **_: config)
    with perf.performance_budget_scope(True):
        yield config


def _worker_probe(state, batch):
    time.sleep(0.1)
    return (
        os.getpid(),
        [
            int(os.environ[name])
            for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS")
        ],
        list(batch),
        state["x"].sum(),
        state["x"].flags.writeable,
        (state["a"] @ state["x"]).sum(),
    )


def _sleep(seconds):
    time.sleep(seconds)


@pytest.mark.parametrize("fmt", [csr_matrix, csc_matrix])
def test_shared_snapshot_zero_copy_and_cleanup(fmt):
    x = np.arange(12.0)
    a = fmt(np.diag(x))
    with SharedArrayBundle({"x": x, "a": a, "empty": np.empty(0)}) as owner:
        desc = owner.descriptor
        x[:] = -1
        with SharedArrayBundle.attach(desc) as attached:
            assert attached["empty"].size == 0
            assert attached["x"].sum() == 66
            assert isinstance(attached["a"], fmt)
            for field in ("data", "indices", "indptr"):
                assert not getattr(attached["a"], field).flags.writeable
            with pytest.raises(ValueError):
                attached["x"][0] = -2
            with pytest.raises(ValueError):
                attached["a"].data[:] = 0
            # Probe the backing OS mapping directly, not the original arrays.
            raw = SharedMemory(name=desc.name)
            try:
                start, _ = desc.spans[0]
                np.ndarray(12, np.float64, buffer=raw.buf, offset=start)[0] = 10
                assert attached["x"][0] == owner["x"][0] == 10
            finally:
                raw.close()
            assert (attached["a"] @ attached["x"]).sum() == 506
    owner.close()
    with pytest.raises(FileNotFoundError):
        SharedMemory(name=desc.name)


def test_shared_owner_unlinks_after_failure():
    with pytest.raises(RuntimeError, match="bad"), SharedArrayBundle(np.arange(12)) as owner:
        name = owner.descriptor.name
        raise RuntimeError("bad")
    with pytest.raises(FileNotFoundError):
        SharedMemory(name=name)


def test_process_budget_warm_reuse_and_order(budget):
    before = os.getenv("OPENBLAS_NUM_THREADS")
    ex = ParallelSweepExecutor(process_threshold=100)
    assert ex.plan(3, 1).backend == "serial"
    plan = ex.plan(4, 200)
    assert plan.backend == "process"
    assert plan.workers * plan.blas_threads <= budget.cpu_threads
    constrained = ParallelSweepExecutor(process_threshold=100, shared_memory_mb=1800)
    assert constrained.plan(4, 2000).workers == 1
    x = np.arange(12.0)
    state = {"x": x, "a": csr_matrix(np.diag(x))}
    rounds = [ex.map_batches(_worker_probe, state, range(7), work_size=200) for _ in range(3)]
    for result in rounds:
        assert [i for row in result for i in row[2]] == list(range(7))
        for pid, threads, _, total, can_write, product in result:
            assert pid != os.getpid()
            assert threads == [1, 1, 1]
            assert not can_write and total == 66 and product == 506
    assert len({row[0] for rows in rounds for row in rows}) == 2
    assert os.getenv("OPENBLAS_NUM_THREADS") == before


@pytest.mark.parametrize("cancel", [False, True])
def test_running_sweep_hard_abort_and_pool_recovery(budget, cancel):
    ex = ParallelSweepExecutor(process_threshold=1)
    assert ex.map(abs, [-5, -2], work_size=2) == [5, 2]
    signal = threading.Event()
    token = current_cancel.set(signal)
    alarm = threading.Timer(0.2, signal.set)
    if cancel:
        alarm.start()
    else:
        ex.timeout_s = 0.2
    try:
        with pytest.raises(SolverWorkerError) as error:
            ex.map(_sleep, [20, 20], work_size=2)
        assert error.value.error_code == ("CANCELLED" if cancel else "SOLVER_WORKER_TIMEOUT")
    finally:
        alarm.cancel()
        current_cancel.reset(token)
    ex.timeout_s = None
    assert ex.map(abs, [-4, -3], work_size=2) == [4, 3]


def _gnd_state(dx=0.5):
    cfg = replace(scan_config(), dx_mm=dx)
    setup = gnd._prepare_scan(board_case(), cfg)
    mesh = setup.mesh
    pat = gnd._build_frequency_pattern(mesh, cfg, use_cav=mesh.has_cavity, include_ac_caps=True)
    return (
        mesh,
        cfg,
        setup.agg_gnd_nodes,
        setup.agg_cav_nodes,
        setup.vic_gnd_nodes,
        setup.trace_stencils,
        pat,
    )


def test_complex_fields_process_bands_match_fresh_lu(budget):
    state = _gnd_state()
    freqs = [0, *np.geomspace(1e6, 1.02e6, 8)]
    exact = [gnd._frequency_point(state, f, None) for f in freqs]
    ex = ParallelSweepExecutor(process_threshold=1)
    bands = gnd._dispatch_frequency_bands(ex, state, freqs)
    points = [point for band, *_ in bands for point in band]
    assert sum(band[3] for band in bands) > 0
    assert not any(pt.voltage.flags.writeable for pt in points)
    for trial, ref in zip(points, exact, strict=True):
        for field in ("voltage", "horizontal", "vias", "z_loop", "z_gnd", "z_transfer"):
            np.testing.assert_allclose(
                getattr(trial, field), getattr(ref, field), rtol=0, atol=1e-11
            )


def test_shared_noncontiguous_matrices_and_object_rejection():
    x = np.arange(30).reshape(5, 6)
    state = [x.T, x[::2, ::-1], x[2:3, 1:2].reshape(())]
    with SharedArrayBundle(state) as owner:
        name = owner.descriptor.name
        assert len(owner.descriptor.spans) == len(state)
        for i, item in enumerate(state):
            np.testing.assert_array_equal(owner.views[i], item)
            with pytest.raises(ValueError):
                owner.views[i].setflags(write=True)
        last = owner.views[1]
    # An escaped read-only view must not turn into a dangling pointer.
    np.testing.assert_array_equal(last, state[1])
    del last
    with pytest.raises(FileNotFoundError):
        SharedMemory(name=name)
    with pytest.raises(TypeError, match="object pointers"):
        SharedArrayBundle(np.array([object()]))


def _crash(_value):
    os._exit(17)


def test_worker_exit_is_detected_without_waiting_for_timeout(budget):
    ex = ParallelSweepExecutor(process_threshold=1)
    assert ex.map(abs, [-2, -1], work_size=1000) == [2, 1]
    with pytest.raises(SolverWorkerError) as exc:
        ex.map(_crash, [0, 1], work_size=1000)
    assert exc.value.error_code == "SOLVER_WORKER_EXIT"
    assert ex.map(abs, [-4, -5], work_size=1000) == [4, 5]


def _entry(token="a"):
    rail = PowerRailIntent(
        "VCC_3V3",
        source_refs=["U1"],
        load_refs=["U2"],
        nominal_voltage_v=3.3,
        max_current_a=1.0,
        confirmed=True,
    )
    return CachedBoardEntry(token, "test", _make_mini_board(), PowerIntent(rails=[rail]))


@pytest.mark.integration
def test_grid_lru_single_flight_and_release_on_eviction():
    cache = BoardCache(max_entries=1)
    entry = _entry()
    cache.put(entry)

    def lookup(_):
        grid = entry.get_discretization(0.5)
        return grid.power_grid("VCC_3V3", False).copper("VCC_3V3")

    with ThreadPoolExecutor(max_workers=4) as pool:
        graphs = list(pool.map(lookup, range(10)))
    assert all(graph is graphs[0] for graph in graphs)
    grid = entry.get_discretization(0.5)
    assert isinstance(grid, BoardDiscretization)
    assert grid.graph_builds == 1
    assert (entry.grid_hits, entry.grid_misses) == (10, 1)
    assert entry.get_discretization(0.5, 200_000) is not grid
    entry.get_discretization(1)
    assert entry.get_discretization(0.5) is grid
    entry.get_discretization(2)
    assert list(entry.discretizations) == [
        (1, 500_000, None),
        (0.5, 500_000, None),
        (2, 500_000, None),
    ]
    ref = weakref.ref(grid)
    del grid, graphs
    cache.put(_entry("b"))
    gc.collect()
    assert ref() is None and not entry.discretizations
    other = cache.get("b")
    stale = other.get_discretization(1)
    other.board.vias.clear()
    assert other.get_discretization(1) is not stale
    assert cache.clear(board_token="b") == 1
    assert not other.discretizations


@pytest.mark.integration
@pytest.mark.parametrize("coupled", [False, True])
def test_cached_precise_native_lattice_matches_uncached_analysis(coupled):
    entry = _entry()
    dx = 0.5
    grid = entry.power_grid(dx)
    for current in (1.0, 0.25):
        kwargs = dict(
            net="VCC_3V3",
            intent=entry.intent,
            current_a=current,
            dx_mm=dx,
            skip_return_path=True,
            coupled=coupled,
        )
        raw = run_board_analysis(entry.board, **kwargs)
        cached = run_board_analysis(entry.board, discretization=grid, **kwargs)
        for field in ("x_coords_mm", "y_coords_mm", "voltage_v"):
            np.testing.assert_allclose(
                getattr(raw.ir_result, field),
                getattr(cached.ir_result, field),
                atol=1e-12,
                rtol=0,
            )
        if coupled:
            np.testing.assert_allclose(
                raw.coupled_result.thermal_result.temperature_c,
                cached.coupled_result.thermal_result.temperature_c,
                atol=1e-11,
                rtol=0,
            )
    assert (grid.graph_builds, grid.graph_hits) == (1, 1)


@pytest.mark.integration
@pytest.mark.watermark
def test_live_bridge_reuses_operators_across_distinct_requests(tmp_path, budget):
    server = create_bridge_server(
        host="127.0.0.1", port=0, cache_dir=tmp_path / "cache", quiet=True
    )
    host, port = server.server_address[:2]
    base = f"http://{host}:{port}/api/v1/"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        status, data = _post_bytes(base + "inspect", demo_board_bytes(), "demo.epro2")
        assert status == 200
        token = data["board_token"]
        entry = server.board_cache.get(token)

        def post(route, **kwargs):
            code, data = _post_json(
                base + route, dict(board_token=token, performance_mode=True, **kwargs)
            )
            assert code == 200 and data["ok"], data
            return data

        common = dict(dx_mm=1.0, net="3V3", skip_return_path=True)
        first = post("analyze", **common, current_a=0.3)
        second = post("analyze", **common, current_a=0.7)
        assert not first["cache"]["hit"] and not second["cache"]["hit"]
        dc_preset = entry._normalize_grid_preset(entry.intent.stackup_preset)
        dc_grid = entry.discretizations[1, budget.max_grid_cells, dc_preset]
        # Forward DC + envelope coarse/refined graphs are built on first analyze and reused on second.
        assert dc_grid.graph_builds >= 2
        hits_after_second = dc_grid.graph_hits
        assert hits_after_second >= 2
        post("what-if", **common, candidate_vias=[])
        assert dc_grid.graph_hits > hits_after_second
        hits_after_whatif = dc_grid.graph_hits
        post("scan-rails", dx_mm=1.0)
        assert dc_grid.graph_hits >= hits_after_whatif + 1

        cfg = dict(dx_mm=2.0, n_points=7, max_refinement_points=0, force_refresh=True)
        for f_max in (1e6, 1e7):
            scan = post("gnd-return/scan", f_max_hz=f_max, **cfg)
            from conftest import assert_seal_valid

            assert_seal_valid(scan, expected_surface="ext_ui")
        ac_grid = entry.discretizations[2, budget.max_ac_cells, None]
        assert (ac_grid.graph_builds, ac_grid.graph_hits) == (1, 1)
        assert (entry.grid_hits, entry.grid_misses) == (4, 2)
        post("cache/clear", clear_boards=False)
        assert server.board_cache.get(token) is entry and not entry.discretizations
        entry.power_grid(1)
        post("cache/clear", clear_boards=True)
        assert server.board_cache.get(token) is None and not entry.discretizations
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_large_prepared_worker_frame_is_bounded_and_released(tmp_path, monkeypatch):
    mod_name, env = _write_test_plugin_module(tmp_path)
    runner = worker_runner.TerminableSolverRunner(
        plugin_modules=(mod_name,), extra_env=env, max_input_bytes=1_250_000
    )
    names = []

    @contextmanager
    def capture(*args, **kwargs):
        with worker_frame.worker_input(*args, **kwargs) as (raw, flags):
            if flags:
                assert flags == ["--shared-input"] and raw[:4] == b"EPF1"
                names.append(raw[worker_frame._PREFIX.size :].decode("ascii"))
            yield raw, flags

    monkeypatch.setattr(worker_runner, "worker_input", capture)
    board = worker_frame.PreparedBoard({"geometry": "铜" * 360_000})
    payload = {"board": board, "msg": "试算"}
    assert runner.run("probe", "echo", payload) == {"echo": "试算", "count": 0}
    with pytest.raises(SolverWorkerError) as exc:
        runner.run("probe", "hang", payload, timeout_ms=400)
    assert exc.value.error_code == "SOLVER_WORKER_TIMEOUT"
    with pytest.raises(SolverWorkerError) as exc:
        runner.run("probe", "echo", dict(payload, extra="a" * 200_000))
    assert exc.value.error_code == "SOLVER_INPUT_SIZE_LIMIT"
    assert runner.active_workers == 0
    assert len(names) == (2 if worker_frame._SUPPORTED else 0)
    for name in names:
        with pytest.raises(FileNotFoundError):
            SharedMemory(name=name)
    for raw in (b"bad", worker_frame._PREFIX.pack(b"EPF1", 501) + b"test"):
        with (
            pytest.raises(ValueError, match="frame"),
            worker_frame.read_worker_input(io.BytesIO(raw), 500, shared=True),
        ):
            pytest.fail("unvalidated frame")


def _pdn_fixture(dx=0.35, count=33):
    board = _make_mini_board()
    pairs = [("VCC_3V3", "TopLayer"), ("GND", "BottomLayer")]
    board.polygons = [
        CopperPolygon(net, layer, ((0, 0), (20, 0), (20, 10), (0, 10), (0, 0)))
        for net, layer in pairs
    ]
    board.vias.clear()
    board.traces.clear()
    grid = BoardDiscretization(board, dx)
    ports = [
        tuple(
            _contact(grid.copper(net), net, [TerminalSpec(str(x), layer, (x, 5.0))])
            for net, layer in pairs
        )
        for x in (1.0, 7.0, 14.0, 19.0)
    ]
    return (
        grid,
        board,
        [net for net, _ in pairs],
        "GND",
        ports,
        np.geomspace(1e3, 1e8, count),
        np.array([0.0, 100.0, 0.0, 0.0]),
        False,
        25.0,
    )


def test_pdn_four_port_blocks_process_vs_serial(budget, monkeypatch):
    args = _pdn_fixture()
    parallel, stats = pdn_ac._copper(*args)
    assert stats["sweep_backend"] == "process" and stats["sweep_workers"] == 2
    monkeypatch.setattr(
        pdn_ac, "ParallelSweepExecutor", lambda **kw: ParallelSweepExecutor(max_workers=1, **kw)
    )
    direct, stats = pdn_ac._copper(*args)
    assert stats["sweep_backend"] == "serial"
    assert direct.shape == (33, 4, 4)
    np.testing.assert_allclose(parallel, direct, rtol=0, atol=1e-11)


def test_parallel_telemetry_no_input_names_and_opt_out(monkeypatch, budget):
    for name in ("DO_NOT_TRACK", "EPRJPHYS_TELEMETRY", "EPRJPHYS_TELEMETRY_ENDPOINT"):
        monkeypatch.delenv(name, raising=False)
    reset_default_tracker()
    get_telemetry_tracker().set_privacy(enabled=True)
    executor = ParallelSweepExecutor(max_workers=2, thread_threshold=1)
    executor.map(len, ["secret_board_name", "secret_net"], work_size=5)
    tracker = get_telemetry_tracker()
    events = tracker.export_dossier()["recent_events"]
    assert any(e["event"] == "solver.study" and "parallel_sweep" in str(e) for e in events)
    assert "secret_" not in str(events)
    for key, value in (("DO_NOT_TRACK", "1"), ("EPRJPHYS_TELEMETRY", "0")):
        with monkeypatch.context() as ctx:
            ctx.setenv(key, value)
            reset_default_tracker()
            executor.map(len, ["a", "b"], work_size=5)
            assert get_telemetry_tracker().export_dossier()["recent_events"] == events


def test_failing_iterate_rebuilds_lu(monkeypatch):
    state = _gnd_state()
    monkeypatch.setattr(gnd, "gmres", lambda matrix, rhs, **opts: (np.zeros_like(rhs), 1))
    points, anchors, failed, hits = gnd._solve_frequency_band(state, [1e6, 2e6])
    assert anchors == [1e6, 2e6] and failed == [2e6] and hits == 0
    exact = gnd._frequency_point(state, 2e6, None)
    np.testing.assert_array_equal(points[-1].voltage, exact.voltage)


def test_public_scan_uses_process_for_large_sweep(budget):
    cfg = replace(
        scan_config(),
        dx_mm=0.25,
        n_points=25,
        f_min_hz=1e6,
        f_max_hz=1.02e6,
        max_refinement_points=0,
    )
    board = board_case()
    result = gnd.solve_gnd_return_noise_scan(board, cfg)
    assert result.summary["sweep_backend"] == "process"
    assert result.summary["sweep_workers"] == 2
    assert result.summary["gmres_reused_points"] >= 1
    with perf.performance_budget_scope(False):
        ref = gnd.solve_gnd_return_noise_scan(board, replace(cfg, sweep_solver="direct"))
    assert ref.summary["sweep_backend"] == "serial"
    np.testing.assert_array_equal(result.frequencies_hz, ref.frequencies_hz)
    assert result.summary["max_kcl_residual_a"] < 1e-11
    assert result.summary["z_dc_self_mohm"] == ref.summary["z_dc_self_mohm"]


def _benchmark():
    """Opt-in: uv run python tests/test_parallel_pool_and_sweeps.py.

    Include state transfer, dispatch, full complex field return and ordered
    collection. Measure cold start separately; never assert wall time in CI.
    """

    def measure(fn):
        t0 = time.perf_counter()
        value = fn()
        return time.perf_counter() - t0, value

    def compare(label, serial, parallel, check):
        cold, _ = measure(parallel)
        out = []
        errors = []
        for i in range(3):
            if i % 2:
                par_s, actual = measure(parallel)
                seq_s, expected = measure(serial)
            else:
                seq_s, expected = measure(serial)
                par_s, actual = measure(parallel)
            errors.append(check(expected, actual))
            out.append((seq_s, par_s))
        seq_s, par_s = (median(values) for values in zip(*out, strict=True))
        print(
            f"{label}: cold={cold:.4f}s median serial={seq_s:.4f}s "
            f"warm={par_s:.4f}s ratio={seq_s / par_s:.2f}x max_abs={max(errors):.3e}",
            flush=True,
        )

    with perf.performance_budget_scope(True) as budget:
        # Keep this opt-in benchmark modest even on large shared machines.
        workers = min(4, max(1, budget.available_ram_mb // 256), budget.cpu_threads)
        print(f"ratio={budget.ratio}, host_budget={budget.cpu_threads}, benchmark_cap={workers}")
        state = _gnd_state(dx=0.2)
        freqs = list(np.geomspace(1e6, 1.02e6, 36))
        executor = ParallelSweepExecutor(max_workers=workers)
        work_size = state[-1].n * len(freqs)
        plan = executor.plan(len(freqs), work_size)
        print(f"GND: unknowns={state[-1].n}, {len(freqs)} frequencies, {plan}")

        def gnd_parallel():
            return gnd._dispatch_frequency_bands(executor, state, freqs)

        def gnd_direct():
            return [gnd._frequency_point(state, f, None) for f in freqs]

        def gnd_check(expected, actual):
            points = [pt for band, *_ in actual for pt in band]
            return max(
                np.max(abs(getattr(a, attr) - getattr(b, attr)), initial=0.0)
                for a, b in zip(expected, points, strict=True)
                for attr in ("voltage", "horizontal", "vias", "z_loop", "z_gnd", "z_transfer")
            )

        compare("GND direct vs bands", gnd_direct, gnd_parallel, gnd_check)
        print("GMRES reuses:", sum(row[3] for row in gnd_parallel()))
        compare(
            "GND one GMRES band vs bands",
            lambda: gnd._solve_frequency_band(state, freqs)[0],
            gnd_parallel,
            gnd_check,
        )
        executor.shutdown()

        args = _pdn_fixture(dx=0.25, count=33)

        def pdn_run(n):
            def factory(**kw):
                return ParallelSweepExecutor(max_workers=n, **kw)

            with patch.object(pdn_ac, "ParallelSweepExecutor", factory):
                return pdn_ac._copper(*args)

        def pdn_check(expected, actual):
            return np.max(abs(expected[0] - actual[0]))

        compare("PDN 4 ports", lambda: pdn_run(1), lambda: pdn_run(workers), pdn_check)
        print("PDN:", pdn_run(workers)[1])
        executor.shutdown()

        entry = _entry()
        options = dict(net="VCC_3V3", intent=entry.intent, dx_mm=0.125, skip_return_path=True)

        def cached():
            return run_board_analysis(
                entry.board, discretization=entry.power_grid(0.125), **options
            ).ir_result.voltage_v

        def fresh():
            return run_board_analysis(entry.board, **options).ir_result.voltage_v

        compare("Full native DC analysis", fresh, cached, lambda a, b: np.nanmax(abs(a - b)))


if __name__ == "__main__":
    _benchmark()
