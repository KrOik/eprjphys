"""Progress is observable before the solve completes and never changes its answer."""

from __future__ import annotations

import json
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from shapely.geometry import box

from eprjphys import pipeline
from eprjphys.core import performance_mode as perf
from eprjphys.core.intent import PowerIntent, PowerRailIntent
from eprjphys.core.progressive import (
    ProgressiveTracker,
    StageSpec,
    ThroughputCalibrator,
    current_progressive_tracker,
    emit_solver_event,
    estimate_analyze_stages,
    estimate_ci_stages,
    estimate_gnd_scan_stages,
    estimate_rail_scan_stages,
    progressive_tracker_scope,
)
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.solvers import gnd_return as gnd
from eprjphys.solvers import thermal_25d as thermal
from eprjphys.solvers.dc_ir_25d import LayerCopperSpec, TerminalSpec
from eprjphys.solvers.parallel_pool import ParallelSweepExecutor
from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel
from test_field_studies import board_case, scan_config
from test_pipeline import _make_two_rail_board


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


@pytest.fixture
def budget(monkeypatch):
    config = replace(perf.compute_performance_budget(), cpu_threads=2, available_ram_mb=2048)
    monkeypatch.setattr(perf, "compute_performance_budget", lambda **_: config)
    with perf.performance_budget_scope(True):
        yield
    ParallelSweepExecutor.shutdown()


def _tracker(stages, **kwargs):
    return ProgressiveTracker(stages, calibrator=ThroughputCalibrator(), **kwargs)


def test_concurrent_replay_cursors_are_contiguous_detached_and_idempotent():
    n = 240
    t = _tracker([StageSpec("scan", "扫描", 1, 10)])
    t.start_stage("scan")

    def publish(i):
        patch = {"values": [i]}
        seq = t.emit_delta("row", patch)
        patch["values"].clear()
        t.update_subprogress("scan", i / n, f"已完成 {i}", i, n)
        return seq

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sorted(pool.map(publish, range(1, n + 1))) == list(range(1, n + 1))
    latest, frames = t.deltas_since(0)
    assert latest == n
    assert [f["seq"] for f in frames] == list(range(1, n + 1))
    assert sorted(f["patch"]["values"][0] for f in frames) == list(range(1, n + 1))
    assert [f["at_ms"] for f in frames] == sorted(f["at_ms"] for f in frames)
    assert t.deltas_since(n // 2) == (n, frames[n // 2 :])
    assert t.deltas_since(n) == (n, [])
    frames[0]["patch"]["values"].clear()
    assert t.deltas_since(0)[1][0]["patch"]["values"]
    assert t.snapshot_progress()["stages"][0]["done_units"] == n
    assert t.snapshot_progress()["percent"] < 100
    t.emit_delta("last", {}, stage_id="scan", mark_stage_done=True)
    final = t.snapshot_progress()
    assert final["state"] == "done" and final["percent"] == 100
    assert final["eta_ms"] == 0 and final["pending_items"] == []
    assert final == t.snapshot_progress()
    json.dumps(final, allow_nan=False)


def test_atomic_cursor_during_final_publication_does_not_lock_large_frame_copy(monkeypatch):
    from eprjphys.core import progressive

    t = _tracker([StageSpec("audit", "版图体检", 1, 10)])
    t.start_stage("audit")
    for i in range(7):
        t.emit_delta("partial", {"values": [i]})
    copying, release = threading.Event(), threading.Event()
    original = progressive.deepcopy

    def pause_copy(value):
        if isinstance(value, list) and not copying.is_set():
            copying.set()
            assert release.wait(5), "frame copy blocked the publisher"
        return original(value)

    monkeypatch.setattr(progressive, "deepcopy", pause_copy)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reader = pool.submit(t.read_since, 6)
        try:
            assert copying.wait(5)
            assert t.emit_delta("audit", {"values": [7]}, mark_stage_done=True) == 8
        finally:
            release.set()
        cursor, frames, progress = reader.result()
    assert cursor == 7 and [f["seq"] for f in frames] == [7]
    assert progress["state"] == "running" and progress["pending_items"] == ["audit"]
    cursor, frames, progress = t.read_since(cursor)
    assert cursor == 8 and [f["seq"] for f in frames] == [8]
    assert progress["state"] == "done" and not progress["pending_items"]
    frames[0]["patch"]["values"].clear()
    assert t.deltas_since(7)[1][0]["patch"]["values"] == [7]
    assert t.read_since(8) == (8, [], progress)


def test_context_isolation_unsubscribe_and_failure_freeze():
    seen = []
    t = _tracker([StageSpec("a", "冷态", 1, 10)])
    off = t.register_callback("cold_dc", seen.append)
    with pytest.raises(RuntimeError, match="failed"), progressive_tracker_scope(t):
        t.start_stage("a")
        assert current_progressive_tracker() is t
        emit_solver_event("cold_dc", 1)
        with progressive_tracker_scope(None):
            assert current_progressive_tracker() is None
            emit_solver_event("cold_dc", 2)
        assert current_progressive_tracker() is t
        off()
        off()
        emit_solver_event("cold_dc", 3)
        raise RuntimeError("failed")
    assert seen == [1] and current_progressive_tracker() is None
    assert t.deltas_since(0) == (0, [])
    snap = t.snapshot_progress()
    assert snap["state"] == snap["stages"][0]["status"] == "error"
    assert snap["eta_ms"] is None
    t.finish()
    assert t.snapshot_progress() == snap


def test_interpolation_and_skipped_stage_are_not_throughput_samples():
    now = [0.0]
    t = _tracker(
        [StageSpec("a", "冷态", 1, 1000), StageSpec("b", "热态", 1, 1000, True)],
        clock=lambda: now[0],
    )
    assert t.snapshot_progress()["state"] == "pending"
    t.start_stage("a")
    now[0] = 1.0
    snap = t.snapshot_progress()
    assert snap["stages"][0]["fraction"] == pytest.approx(0.85 * (1 - math.exp(-1)))
    assert snap["stages"][0]["elapsed_ms"] == 1000
    now[0] = 30
    assert t.snapshot_progress()["percent"] == 42.5
    t.skip_stage("b")
    assert t.snapshot_progress()["percent"] == 92.5
    assert t.snapshot_progress()["pending_items"] == ["a"]
    t.finish()
    assert [s["status"] for s in t.snapshot_progress()["stages"]] == ["done", "skipped"]


def test_eta_blends_rates_then_damps_without_counting_poll_frequency():
    now = [0.0]
    t = _tracker([StageSpec("a", "压降", 100, 1000)], clock=lambda: now[0])
    t.start_stage("a")
    now[0] = 0.05
    t.update_subprogress("a", 0.1, "首批", 1, 10)
    snap = t.snapshot_progress()
    # 10% gives alpha=0.5: prior 0.1, measured 0.2 work units/ms.
    assert snap["eta_ms"] == pytest.approx(90 / 0.15)
    assert snap["current_detail_zh"] == "首批"
    now[0] = 0.1
    t.update_subprogress("a", 0.5, "半程", 5, 10)
    mid = t.snapshot_progress()
    assert 100 < mid["eta_ms"] < snap["eta_ms"]
    assert t.snapshot_progress() == mid
    now[0] = 5.0
    t.update_subprogress("a", 0.4, "迟到的批次", 4, 10)
    late = t.snapshot_progress()
    assert late["percent"] == 50 and late["current_detail_zh"] == "半程"
    assert 0 < late["eta_ms"] <= mid["eta_ms"]
    t.finish_stage("a")
    assert t.snapshot_progress()["eta_ms"] == 0


def test_host_calibrator_median_window_and_live_stage_feedback():
    c = ThroughputCalibrator(window=3)
    for value in (20, 60, 10000, 40, float("nan"), -1):
        c.record("family", value, 2)
    assert c.ms_per_unit("family") == 30
    assert c.estimate("family", 5) == 150
    assert c.ms_per_unit("other") is None
    now = [0.0]
    spec = estimate_gnd_scan_stages(calibrator=c)[1]
    t = ProgressiveTracker([spec], calibrator=c, clock=lambda: now[0])
    t.start_stage(spec.id)
    now[0] = 0.123
    t.finish_stage(spec.id)
    assert estimate_gnd_scan_stages(calibrator=c)[1].prior_ms == pytest.approx(123)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: c.record("parallel", 7 * i, i), range(1, 101)))
    assert c.ms_per_unit("parallel") == 7


def test_physics_priors_follow_work_flags_threads_and_hot_caches():
    board = board_case()
    c = ThroughputCalibrator()
    opts = dict(calibrator=c, coupled=True, include_loop_gnd=True, roi_zoom=True)
    cold = estimate_analyze_stages(board, **opts)
    hot_ids = {"grid_roles", "return_path", "impedance", "layout_audit"}
    hot = estimate_analyze_stages(board, cache_hits=hot_ids, **opts)
    for a, b in zip(cold, hot, strict=True):
        if a.id in hot_ids:
            assert b.weight < 0.01 * a.weight and b.prior_ms < 0.01 * a.prior_ms
        else:
            assert a == b

    def total(stages):
        return sum(s.prior_ms for s in stages)

    assert total(cold) > total(estimate_analyze_stages(board, calibrator=c))
    assert total(cold) < total(estimate_analyze_stages(board, dx_mm=0.125, **opts))
    assert total(cold) < total(
        estimate_analyze_stages(
            estimated_grid_cells=300000, total_primitives=5000, copper_layers=12, **opts
        )
    )
    assert total(cold) > total(
        estimate_analyze_stages(board, cpu_threads=8, performance_mode=True, **opts)
    )
    assert total(estimate_gnd_scan_stages(n_points=21)) > total(
        estimate_gnd_scan_stages(n_points=7)
    )
    assert total(estimate_rail_scan_stages(rail_count=5)) > total(estimate_rail_scan_stages())
    ci = estimate_ci_stages(board, rail_count=5, **opts)
    assert len(ci) == 6 and ci[3].id == "S3:physics"
    assert (
        ci[3].weight > estimate_ci_stages(board, rail_count=5, cache_hits=hot_ids, **opts)[3].weight
    )


def _solve_board(**options):
    return thermal.solve_coupled_electro_thermal_from_board(
        board_case(),
        "GND",
        [TerminalSpec("ref", "Top", (1.5, 3.5), voltage_v=0.0)],
        [TerminalSpec("load", "Bot", (14.5, 3.5), current_a=1.0)],
        dx_mm=1.0,
        dy_mm=1.0,
        **options,
    )


def _solve_layers():
    return thermal.solve_coupled_electro_thermal_25d(
        [LayerCopperSpec("Top", 35e-6, polygons=[box(0, 0, 10, 3)])],
        [TerminalSpec("ref", "Top", (0.5, 1.5), voltage_v=3.3)],
        [TerminalSpec("load", "Top", (9.5, 1.5), current_a=1.0)],
        dx_mm=1.0,
        dy_mm=1.0,
    )


def _assert_electrothermal_identical(a, b):
    assert a.trace == b.trace and a.cold_dc == b.cold_dc
    assert a.via_check == b.via_check
    assert a.thermal_result.temperature_c.tobytes() == b.thermal_result.temperature_c.tobytes()
    for name in ("voltage_v", "current_density_a_per_mm2", "joule_power_map_w"):
        assert (
            getattr(a.final_ir_result, name).tobytes() == getattr(b.final_ir_result, name).tobytes()
        )


@pytest.mark.parametrize("use_cache", [True, False])
def test_board_cold_dc_before_thermal_fill_and_iterations(monkeypatch, use_cache):
    expected = _solve_board(use_cache=use_cache)
    t = _tracker(estimate_analyze_stages(coupled=True))
    events = []
    fill = thermal._rasterize_board_copper_fill

    def traced_fill(*args, **kwargs):
        events.append(("fill", None))
        return fill(*args, **kwargs)

    monkeypatch.setattr(thermal, "_rasterize_board_copper_fill", traced_fill)
    t.register_callback("cold_dc", lambda result: events.append(("cold", result)))
    t.register_callback("thermal_iteration", lambda step: events.append(("step", step)))
    with progressive_tracker_scope(t):
        actual = _solve_board(
            use_cache=use_cache, on_cold_dc=lambda result: events.append(("direct", result))
        )
    assert [k for k, _ in events] == ["direct", "cold", "fill"] + ["step"] * expected.iterations
    cold = events[0][1]
    assert cold is events[1][1] and cold.via_currents
    assert cold.max_ir_drop_v == actual.trace[0].max_ir_drop_v
    assert [e["max_delta_t_c"] for _, e in events[3:]] == [s.max_delta_t_c for s in expected.trace]
    assert "电热耦合迭代第" in t.snapshot_progress()["current_detail_zh"]
    assert t.deltas_since(0) == (0, [])  # no live arrays retained or serialized
    _assert_electrothermal_identical(actual, expected)


def test_layer_iterations_and_cooperative_cancel():
    t = _tracker(estimate_analyze_stages(coupled=True))
    events = []
    t.register_callback("thermal_iteration", events.append)
    expected = _solve_layers()
    with progressive_tracker_scope(t):
        actual = _solve_layers()
    assert [e["iteration"] for e in events] == list(range(1, expected.iterations + 1))
    _assert_electrothermal_identical(actual, expected)

    stop = threading.Event()
    t = _tracker(estimate_analyze_stages(coupled=True), cancel_event=stop)
    t.register_callback("thermal_iteration", lambda _: stop.set())
    with pytest.raises(SolverWorkerError) as exc, progressive_tracker_scope(t):
        _solve_layers()
    assert exc.value.error_code == "CANCELLED"
    assert t.snapshot_progress()["state"] == "error"
    assert t.snapshot_progress()["stages"][3]["done_units"] == 1


def test_cancel_from_cold_dc_before_any_thermal_work(monkeypatch):
    stop = threading.Event()
    token = current_cancel.set(stop)
    monkeypatch.setattr(
        thermal,
        "_rasterize_board_copper_fill",
        lambda *_: pytest.fail("assembled after cancellation"),
    )
    try:
        with pytest.raises(SolverWorkerError) as exc:
            _solve_board(on_cold_dc=lambda _: stop.set())
        assert exc.value.error_code == "CANCELLED"
    finally:
        current_cancel.reset(token)


def test_serial_rail_callback_alone_is_detached(monkeypatch):
    from eprjphys.orchestration import rail_scan

    board = _make_two_rail_board()
    # Only pin the outer rail loop. Leave each individual solve in normal
    # mode, with the same numerics as the uninstrumented reference.
    config = replace(perf.compute_performance_budget(), cpu_threads=1)
    monkeypatch.setattr(rail_scan, "current_performance_budget", lambda: config)
    rows = []

    def consume(item):
        rows.append((item["net"], item["rank"]))
        item["precheck"].clear()

    ref = pipeline.scan_all_rails(board, dx_mm=0.5, coupled=False)
    result = pipeline.scan_all_rails(board, dx_mm=0.5, coupled=False, on_rail_done=consume)
    assert rows == [("+3V3", 0), ("+5V0", 0)]
    assert result.to_dict() == ref.to_dict()


def test_parallel_rail_emits_in_completion_order_and_ranks_deterministically(monkeypatch, budget):
    board = _make_two_rail_board()
    original = pipeline.run_board_analysis
    bundles = {}

    def capture(*args, **kwargs):
        result = original(*args, **kwargs)
        bundles[kwargs["net"]] = result
        return result

    # Replay the exact same numerical inputs in reverse completion order. Moving
    # the BLAS calls across a barrier itself changes the native thread budget.
    monkeypatch.setattr(pipeline, "run_board_analysis", capture)
    ref = pipeline.scan_all_rails(board, dx_mm=0.5, coupled=False)
    t = _tracker(estimate_rail_scan_stages(board, rail_count=2))
    release = threading.Event()
    rows = []

    def controlled(*args, **kwargs):
        assert current_progressive_tracker() is t
        if kwargs["net"] == "+3V3":
            assert release.wait(10), "first submission blocked progress from the second rail"
        return bundles[kwargs["net"]]

    def consume(row):
        rows.append(row)
        if row["net"] == "+5V0":
            assert t.deltas_since(1)[1][0]["patch"]["rail"]["net"] == "+5V0"
            release.set()

    monkeypatch.setattr(pipeline, "run_board_analysis", controlled)
    with progressive_tracker_scope(t):
        result = pipeline.scan_all_rails(board, dx_mm=0.5, coupled=False, on_rail_done=consume)
    assert [row["net"] for row in rows] == ["+5V0", "+3V3"]
    assert [(r.net, r.rank) for r in result.rails] == [("+3V3", 1), ("+5V0", 2)]
    assert result.to_dict() == ref.to_dict()
    _, frames = t.deltas_since(0)
    assert [f["item_key"] for f in frames] == ["rails_init", "rail_item", "rail_item"]
    assert frames[0]["patch"]["board_name"] == board.name
    assert [f["patch"]["done_rails"] for f in frames[1:]] == [1, 2]
    assert t.snapshot_progress()["percent"] == 100


def test_cancel_one_rail_request_never_yields_a_success_or_cancels_another():
    board = _make_two_rail_board()
    t = _tracker(estimate_rail_scan_stages(board, rail_count=2))
    other = _tracker(estimate_rail_scan_stages(board, rail_count=2))

    with pytest.raises(SolverWorkerError) as exc, progressive_tracker_scope(t):
        pipeline.scan_all_rails(board, on_rail_done=lambda _: t.cancel_event.set())
    assert exc.value.error_code == "CANCELLED"
    _, frames, progress = t.read_since(0)
    assert [f["item_key"] for f in frames] == ["rails_init", "rail_item"]
    assert progress["state"] == "error" and progress["percent"] < 100
    assert not other.cancel_event.is_set()
    with progressive_tracker_scope(other):
        result = pipeline.scan_all_rails(board)
    assert len(result.rails) == 2 and other.snapshot_progress()["state"] == "done"


def test_rail_skips_keep_pre_exclusions_separate_and_preserve_order(monkeypatch, budget):
    board = _make_two_rail_board()
    intent = PowerIntent(rails=[PowerRailIntent(n) for n in ("+5V0", "MISSING", "+3V3")])

    def fail(*args, **kwargs):
        raise ValueError("no roles")

    monkeypatch.setattr(pipeline, "run_board_analysis", fail)
    t = _tracker(estimate_rail_scan_stages(rail_count=2))
    rows = []
    with progressive_tracker_scope(t):
        result = pipeline.scan_all_rails(board, intent=intent, on_rail_done=rows.append)
    _, frames = t.deltas_since(0)
    assert frames[0]["patch"]["skipped_envelopes"] == [
        {"net": "MISSING", "status": "unrated", "reason": "missing_copper"}
    ]
    assert [f["item_key"] for f in frames[1:]] == ["rail_skipped", "rail_skipped"]
    assert rows == [f["patch"]["skipped_envelope"] for f in frames[1:]]
    assert result.skipped_rails == ["+3V3", "+5V0"]
    assert [r["net"] for r in result.skipped_envelopes] == ["MISSING", "+3V3", "+5V0"]


def _assert_curves(t, result):
    _, frames = t.deltas_since(0)
    json.dumps(frames, allow_nan=False)
    assert frames[0]["item_key"] == "mesh_ports"
    mesh = frames[0]["patch"]
    assert mesh["gnd_net"] == result.gnd_net
    assert mesh["active_gnd_cells"] == result.active_gnd_cells
    assert mesh["active_cavity_cells"] == result.active_cavity_cells
    assert mesh["frequencies_hz"] == sorted(set(mesh["frequencies_hz"]))
    assert set(mesh["frequencies_hz"]) <= set(result.frequencies_hz)
    assert len(frames) >= 3
    rows = {}
    names = ("z_self_loop_mohm", "r_eff_mohm", "xl_mohm", "xc_mohm", "peak_transfer_mohm")
    for frame in frames[1:]:
        assert frame["item_key"] == "freq_batch"
        batch = frame["patch"]
        freqs = batch["frequencies_hz"]
        assert freqs and freqs == sorted(set(freqs))
        for f, *values in zip(freqs, *(batch[k] for k in names), strict=True):
            assert f not in rows
            rows[f] = values
        assert len(rows) == batch["completed_freqs"] <= batch["total_freqs"]
    assert sorted(rows) == result.frequencies_hz
    assert frames[-1]["patch"]["total_freqs"] == len(rows)
    assert t.snapshot_progress()["stages"][1]["done_units"] == len(rows)
    pairs = result.transfer_z_curves["complex_pairs"]
    for i, freq in enumerate(result.frequencies_hz):
        expected = [s["values"][i] for s in result.impedance_component_curves["series"]]
        peak = max((math.hypot(p["real_mohm"][i], p["imag_mohm"][i]) for p in pairs), default=0)
        assert rows[freq] == [*expected, round(peak, 4)]


@pytest.mark.parametrize("solver", ["direct", "krylov"])
def test_gnd_serial_reports_batches_before_the_last_point(monkeypatch, solver):
    board = board_case()
    cfg = replace(scan_config(), sweep_solver=solver, n_points=13)
    ref = gnd.solve_gnd_return_noise_scan(board, cfg)
    t = _tracker(estimate_gnd_scan_stages(board, n_points=cfg.n_points))
    original = gnd._frequency_point
    seen = []

    def probe(*args):
        seen.append(t.deltas_since(0)[0])
        return original(*args)

    monkeypatch.setattr(gnd, "_frequency_point", probe)
    with progressive_tracker_scope(t):
        result = gnd.solve_gnd_return_noise_scan(board, cfg)
    # The serial sweep publishes every two points, in addition to the mesh event.
    assert seen[:5] == [1, 1, 2, 2, 3]
    assert result.to_dict() == ref.to_dict()
    _assert_curves(t, result)


@pytest.mark.parametrize("backend", ["thread", "process"])
def test_gnd_parallel_publishes_each_finished_band_without_reordering_fields(
    monkeypatch,
    budget,
    backend,
):
    board = board_case()
    cfg = replace(scan_config(), n_points=11, max_refinement_points=0)

    def executor(**kwargs):
        kwargs["thread_threshold"] = 1
        kwargs["process_threshold"] = 1 if backend == "process" else 10**9
        return ParallelSweepExecutor(**kwargs)

    monkeypatch.setattr(gnd, "ParallelSweepExecutor", executor)
    ref = gnd.solve_gnd_return_noise_scan(board, cfg)
    t = _tracker(estimate_gnd_scan_stages(board, n_points=cfg.n_points))
    if backend == "thread":
        release = threading.Event()
        original = gnd._solve_frequency_band
        emit = t.emit_delta

        def out_of_order(state, freqs):
            if freqs[0] == ref.frequencies_hz[0]:
                assert release.wait(10), "solver waited for all bands before first notification"
            return original(state, freqs)

        def notify(item_key, patch, **kwargs):
            seq = emit(item_key, patch, **kwargs)
            if item_key == "freq_batch":
                release.set()
            return seq

        monkeypatch.setattr(gnd, "_solve_frequency_band", out_of_order)
        monkeypatch.setattr(t, "emit_delta", notify)
    with progressive_tracker_scope(t):
        result = gnd.solve_gnd_return_noise_scan(board, cfg)
    assert result.to_dict() == ref.to_dict()
    assert t.deltas_since(0)[0] == 3
    _assert_curves(t, result)


def test_cancel_between_points_inside_a_worker_band(monkeypatch):
    stop = threading.Event()
    tracker = _tracker(estimate_gnd_scan_stages(), cancel_event=stop)
    visited = []

    def stop_after_first_point(state, freq, sweep):
        visited.append(freq)
        stop.set()

    monkeypatch.setattr(gnd, "_frequency_point", stop_after_first_point)
    with pytest.raises(SolverWorkerError) as exc, progressive_tracker_scope(tracker):
        gnd._solve_frequency_band((None, scan_config(), None), [1.0, 2.0, 3.0])
    assert exc.value.error_code == "CANCELLED"
    assert visited == [1.0]


def test_gnd_cache_only_complete_results_resealed_on_hit(monkeypatch):
    board = board_case()
    cfg = replace(scan_config(), n_points=11)
    pipeline.clear_gnd_scan_cache()
    try:
        assert pipeline.get_cached_gnd_noise_scan(board, config=cfg) is None
        stop = threading.Event()
        aborted = _tracker(estimate_gnd_scan_stages(board), cancel_event=stop)
        emit = aborted.emit_delta

        def cancel(item_key, patch, **kwargs):
            seq = emit(item_key, patch, **kwargs)
            if item_key == "freq_batch":
                stop.set()
            return seq

        monkeypatch.setattr(aborted, "emit_delta", cancel)
        with pytest.raises(SolverWorkerError) as exc, progressive_tracker_scope(aborted):
            pipeline.run_gnd_noise_scan(board, config=cfg)
        assert exc.value.error_code == "CANCELLED"
        assert not pipeline._GND_RETURN_SCAN_CACHE
        t = _tracker(estimate_gnd_scan_stages(board))
        with progressive_tracker_scope(t):
            fresh = pipeline.run_gnd_noise_scan(board, config=cfg)
        assert not fresh["cache_hit"] and t.deltas_since(0)[0] >= 3
        assert len(pipeline._GND_RETURN_SCAN_CACHE) == 1

        probe = pipeline.get_cached_gnd_noise_scan(board, config=cfg, surface="ext_ui")
        assert probe["cache_hit"] and probe["curves"] == fresh["curves"]
        assert verify_structured_dict(probe).surface == "ext_ui"
        changed = replace(cfg, n_points=cfg.n_points + 1)
        assert pipeline.get_cached_gnd_noise_scan(board, config=changed) is None
        assert len(pipeline._GND_RETURN_SCAN_CACHE) == 1

        hot = _tracker(estimate_gnd_scan_stages(board))
        with progressive_tracker_scope(hot):
            reused = pipeline.run_gnd_noise_scan(board, config=cfg, surface="ext_ui")
        assert reused["cache_hit"] and hot.deltas_since(0) == (0, [])
        assert [s["status"] for s in hot.snapshot_progress()["stages"]][:2] == ["skipped"] * 2
        assert reused["curves"] == fresh["curves"]
        assert verify_structured_dict(fresh).surface == "cli"
        assert verify_structured_dict(reused).surface == "ext_ui"
    finally:
        pipeline.clear_gnd_scan_cache()


def test_fixed_hook_telemetry_contains_no_payload(monkeypatch):
    from eprjphys.solvers import progressive_hooks as hooks

    records = []

    class Probe:
        is_enabled = True

        @staticmethod
        def track(event, **kwargs):
            records.append((event, kwargs))

    monkeypatch.setattr(hooks, "get_telemetry_tracker", Probe)
    board = _make_two_rail_board()
    with progressive_tracker_scope(_tracker(estimate_rail_scan_stages(board))):
        pipeline.scan_all_rails(board, dx_mm=0.5, coupled=False)
    assert records == [
        (
            "solver.study",
            {
                "surface": "solver",
                "status": "ok",
                "properties": {
                    "study": "progressive_rail_scan",
                    "items_bucket": hooks.bucket_count(2),
                },
            },
        )
    ]


@pytest.mark.parametrize("flag", ["DO_NOT_TRACK", "EPRJPHYS_TELEMETRY"])
def test_progress_hooks_obey_both_privacy_switches(monkeypatch, flag):
    from eprjphys.solvers import progressive_hooks as hooks

    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    monkeypatch.setenv(flag, "1" if flag == "DO_NOT_TRACK" else "0")
    probe = hooks.get_telemetry_tracker()
    assert not probe.is_enabled
    calls = []
    monkeypatch.setattr(probe, "track", lambda *a, **k: calls.append(a))
    hooks.record_progress_hook("cold_dc", 3)
    assert not calls


def test_callback_is_a_subscription_not_a_global_remove():
    t = _tracker([])
    seen = []
    callback = seen.append
    off1 = t.register_callback("event", callback)
    off2 = t.register_callback("event", callback)
    off1()
    off1()
    t.emit_solver_event("event", 1)
    off2()
    t.emit_solver_event("event", 2)
    assert seen == [1]
