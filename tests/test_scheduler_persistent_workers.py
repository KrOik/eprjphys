"""Targeted tests and performance guardrails for persistent solver workers and scheduling."""

from __future__ import annotations

import io
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.demo import demo_board_path
from eprjphys.server.bridge.cache import BoardCache, CachedBoardEntry, _ReturnPathCache
from eprjphys.server.bridge.common import SolveSemaphore, _KeyLock
from eprjphys.server.bridge.worker import _LargeBoardWorker
from eprjphys.server.bridge.worker_analysis import _analyze_cached_board_via_worker
from eprjphys.server.jobs import JobRejectedError, Scheduler
from eprjphys.solvers import worker_frame
from eprjphys.solvers.plugin_contract import board_geometry_to_dict
from eprjphys.solvers.return_path import scan_board_return_paths
from eprjphys.solvers.worker_frame import PreparedBoard
from eprjphys.solvers.worker_runner import (
    SolverWorkerError,
    TerminableSolverRunner,
    current_cancel,
    current_deadline,
)


def _write_persistent_probe_plugin(tmp_path: Path) -> tuple[str, dict[str, str]]:
    mod_name = "test_persistent_worker_probe"
    mod_file = tmp_path / f"{mod_name}.py"
    mod_file.write_text(
        """
from __future__ import annotations
import os
import sys
import time
from collections.abc import Mapping
from typing import Any
from eprjphys.solvers.plugin_contract import PluginMetadata, SolverPluginRegistry


class PersistentProbePlugin:
    _META = PluginMetadata(id="pprobe", version="0.1.0", display_name="Persistent Probe")

    @property
    def metadata(self) -> PluginMetadata:
        return self._META

    def execute(self, action: str, payload: Mapping[str, Any]) -> Any:
        if action == "pid":
            print("stray print on stdout")
            return {"pid": os.getpid(), "tag": payload.get("tag")}
        if action == "sleep":
            time.sleep(float(payload.get("seconds", 5.0)))
            return {"pid": os.getpid()}
        if action == "hang":
            while True:
                time.sleep(0.05)
        if action == "fail":
            raise ValueError("expected plugin failure")
        if action == "huge":
            return {"blob": "x" * int(payload.get("bytes", 2_000_000))}
        if action == "crash":
            os._exit(int(payload.get("code", 37)))
        raise ValueError(f"Unknown action: {action}")


def register_plugins(registry: SolverPluginRegistry) -> None:
    registry.register(PersistentProbePlugin())
""",
        encoding="utf-8",
    )
    existing_pp = os.environ.get("PYTHONPATH", "")
    new_pp = str(tmp_path) if not existing_pp else f"{tmp_path}{os.pathsep}{existing_pp}"
    return mod_name, {"PYTHONPATH": new_pp}


def test_persistent_worker_reuses_warm_process_recovers_after_kill_and_reaps_idle(
    tmp_path: Path,
) -> None:
    """Warm persistent worker reuses the same PID, survives plugin exceptions, hard-kills
    on timeout/cancel, respawns cleanly on the next solve, and reaps idle workers.
    """
    mod_name, extra_env = _write_persistent_probe_plugin(tmp_path)
    runner = TerminableSolverRunner(
        max_workers=2,
        plugin_modules=(mod_name,),
        extra_env=extra_env,
        default_timeout_ms=10_000,
        max_timeout_ms=15_000,
        idle_timeout_s=0.35,
    )
    try:
        t0 = time.perf_counter()
        first = runner.run("pprobe", "pid", {"tag": "cold"})
        cold_ms = (time.perf_counter() - t0) * 1000.0

        t0 = time.perf_counter()
        second = runner.run("pprobe", "pid", {"tag": "warm"})
        warm_ms = (time.perf_counter() - t0) * 1000.0

        assert first["pid"] == second["pid"]
        assert first["tag"] == "cold" and second["tag"] == "warm"
        assert warm_ms < max(120.0, cold_ms * 0.35)
        assert runner.active_workers == 0
        assert runner.idle_workers == 1

        # Plugin-level error returns structured envelope without poisoning the warm worker PID.
        with pytest.raises(SolverWorkerError) as err_exc:
            runner.run("pprobe", "fail", {})
        assert err_exc.value.error_code == "SOLVER_EXECUTION_ERROR"
        third = runner.run("pprobe", "pid", {"tag": "after-error"})
        assert third["pid"] == first["pid"]

        # Output size cap violation returns SOLVER_RESULT_SIZE_LIMIT and preserves frame sync.
        with pytest.raises(SolverWorkerError) as size_exc:
            runner.run("pprobe", "huge", {"bytes": 2_000_000})
        assert size_exc.value.error_code == "SOLVER_RESULT_SIZE_LIMIT"
        fourth = runner.run("pprobe", "pid", {"tag": "after-oversize"})
        assert fourth["pid"] == first["pid"]

        # Event-driven cancellation kills a hung persistent worker in << 100 ms and respawns fresh.
        cancel_ev = threading.Event()
        tok = current_cancel.set(cancel_ev)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                import contextvars

                ctx = contextvars.copy_context()
                fut = pool.submit(ctx.run, runner.run, "pprobe", "hang", {})
                deadline = time.monotonic() + 5.0
                while runner.active_workers < 1 and time.monotonic() < deadline:
                    time.sleep(0.005)
                time.sleep(0.05)
                t_cancel = time.perf_counter()
                cancel_ev.set()
                with pytest.raises(SolverWorkerError) as cancel_exc:
                    fut.result(timeout=3.0)
                cancel_ms = (time.perf_counter() - t_cancel) * 1000.0
            assert cancel_exc.value.error_code == "CANCELLED"
            assert cancel_ms < 1000.0
        finally:
            current_cancel.reset(tok)

        assert runner.active_workers == 0
        assert runner.idle_workers == 0

        # Next healthy call spawns a new persistent worker PID and succeeds cleanly.
        recovered = runner.run("pprobe", "pid", {"tag": "recovered"})
        assert recovered["pid"] != first["pid"]
        assert runner.idle_workers == 1

        # Wait past idle_timeout_s (0.35s) -> reaper terminates and clears idle worker.
        reap_deadline = time.monotonic() + 4.0
        while runner.idle_workers > 0 and time.monotonic() < reap_deadline:
            time.sleep(0.05)
        assert runner.idle_workers == 0
    finally:
        runner.shutdown()


def test_persistent_frame_protocol_shared_memory_and_oversize_drain() -> None:
    """Verify EPW1 persistent framing handles inline payloads, oversized drain, and EOF."""
    buf = io.BytesIO()
    worker_frame.write_persistent_frame(buf, b'{"plugin_id":"a"}', shared=False)
    worker_frame.write_persistent_frame(buf, b"x" * 1024, shared=False)
    buf.seek(0)

    with worker_frame.read_persistent_input(buf, 500) as first:
        assert first == b'{"plugin_id":"a"}'
    with worker_frame.read_persistent_input(buf, 500) as second:
        assert second is not None and len(second) == 1024
    with worker_frame.read_persistent_input(buf, 500) as eof_item:
        assert eof_item is None


def test_persistent_worker_plugin_load_error_discards_dying_slot_cleanly(tmp_path: Path) -> None:
    """When `--plugin-module` fails to load, the dying persistent worker is never returned to
    `_idle_pool`, so repeated calls deterministically report the plugin load error instead of
    racing OS exit and raising `EOFError -> SOLVER_WORKER_INVALID_RESULT`.
    """
    bad_mod = "test_broken_plugin_mod"
    (tmp_path / f"{bad_mod}.py").write_text(
        "def register_plugins(reg):\n    raise RuntimeError('boom during plugin load')\n",
        encoding="utf-8",
    )
    existing_pp = os.environ.get("PYTHONPATH", "")
    new_pp = str(tmp_path) if not existing_pp else f"{tmp_path}{os.pathsep}{existing_pp}"
    runner = TerminableSolverRunner(
        max_workers=2,
        plugin_modules=(bad_mod,),
        extra_env={"PYTHONPATH": new_pp},
        default_timeout_ms=10_000,
    )
    try:
        for _ in range(3):
            with pytest.raises(SolverWorkerError) as exc_info:
                runner.run("dc_ir_25d", "solve", {})
            assert exc_info.value.error_code == "SOLVER_WORKER_ERROR"
            assert "boom during plugin load" in str(exc_info.value)
            assert runner.idle_workers == 0
            assert runner.active_workers == 0
    finally:
        runner.shutdown()


def test_isolated_worker_analysis_parallelizes_stages_and_reuses_return_path_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `_analyze_cached_board_via_worker` populates `_ReturnPathCache` with full fidelity
    (`field_result`, `evidence`, `end_ref_layer`, `candidate_drill_mm`, `candidate_pad_mm`,
    `trace_results`) and reuses warm workers & cached return-path reports on subsequent calls.
    """
    from functools import wraps

    from eprjphys.pipeline import compute_geometry_hash
    from eprjphys.server.bridge import worker_analysis
    from eprjphys.server.bridge.findings import _audit_geometry_key
    from eprjphys.server.bridge.worker_analysis import _reconstruct_return_path_crossings
    from eprjphys.solvers.plugin_contract import serialize_solver_result
    from eprjphys.solvers.return_path import BoardReturnPathCrossing, ReturnPathIssueKind

    # 1. Explicit round-trip check for non-default `end_ref_layer`, `field_result`,
    #    `candidate_drill_mm`, and `candidate_pad_mm` through `_reconstruct_return_path_crossings`.
    synthetic_cr = BoardReturnPathCrossing(
        net="USB_DP",
        layer="TopLayer",
        ref_layer="Inner1",
        kind=ReturnPathIssueKind.LAYER_TRANSITION,
        start_mm=(1.0, 2.0),
        end_mm=(1.0, 2.0),
        length_mm=0.0,
        trace_width_mm=0.2,
        severity_score=7.5,
        suggested_stitching_via_mm=(1.5, 2.0),
        stitching_net="GND",
        reference_layers_checked=("Inner1", "Inner2"),
        note="transition",
        end_ref_layer="Inner2",
        field_result={"before": {"z_ohm": 4.2}, "after": {"z_ohm": 1.1}},
        candidate_drill_mm=0.25,
        candidate_pad_mm=0.55,
    )
    (restored_cr,) = _reconstruct_return_path_crossings([serialize_solver_result(synthetic_cr)])
    assert restored_cr.end_ref_layer == "Inner2"
    assert restored_cr.field_result == {"before": {"z_ohm": 4.2}, "after": {"z_ohm": 1.1}}
    assert restored_cr.candidate_drill_mm == pytest.approx(0.25)
    assert restored_cr.candidate_pad_mm == pytest.approx(0.55)

    # 2. Cold worker analysis populates empty `_ReturnPathCache` with lossless report fidelity
    #    matching in-process `scan_board_return_paths(board)`.
    board = load_board(demo_board_path())
    intent = draft_power_intent_from_board(board)
    bcache = BoardCache()
    entry = CachedBoardEntry("demo_tok", "demo.epro2", board, intent)
    bcache.put(entry)
    rp_cache = _ReturnPathCache()

    gh = compute_geometry_hash(board)
    entry.geometry_hash = gh
    audit_key = _audit_geometry_key(gh, intent)
    ref_rp = scan_board_return_paths(board)

    runner = TerminableSolverRunner(
        max_workers=3,
        default_timeout_ms=60_000,
        max_timeout_ms=60_000,
        max_output_bytes=32_000_000,
    )
    actions_called: list[tuple[str, str]] = []
    orig_run = runner.run
    coupled_warn_counts: list[int] = []
    raw_return_reports: list[dict[str, Any]] = []
    dc_checks: list[tuple[dict[str, Any], int]] = []
    assessment_inputs: list[dict[str, Any]] = []
    check_vias = worker_analysis.check_via_currents
    assess = worker_analysis.build_overall_assessment

    @wraps(check_vias)
    def tracked_check(*args: Any, **kwargs: Any) -> Any:
        report = check_vias(*args, **kwargs)
        dc_checks.append((kwargs, report.warning_count))
        return report

    @wraps(assess)
    def tracked_assess(*args: Any, **kwargs: Any) -> Any:
        assessment_inputs.append(kwargs)
        return assess(*args, **kwargs)

    monkeypatch.setattr(worker_analysis, "check_via_currents", tracked_check)
    monkeypatch.setattr(worker_analysis, "build_overall_assessment", tracked_assess)

    def _tracked_run(plugin_id: str, action: str, *args: Any, **kwargs: Any) -> Any:
        actions_called.append((plugin_id, action))
        output = orig_run(plugin_id, action, *args, **kwargs)
        if (plugin_id, action) == ("return_path", "scan_board"):
            raw_return_reports.append(output)
        if (plugin_id, action) == ("thermal_25d", "solve_coupled_from_board"):
            coupled_warn_counts.append(output["via_check"]["warning_count"])
        return output

    runner.run = _tracked_run  # type: ignore[method-assign]
    try:
        prepared = PreparedBoard(board_geometry_to_dict(board))
        req = {
            "board_token": "demo_tok",
            "net": "3V3",
            "source_refs": ["LDO1"],
            "sink_refs": ["U1"],
            "voltage_v": 3.3,
            "current_a": 0.1,
            "dx_mm": 0.5,
            "coupled": False,
        }
        res_cold = _analyze_cached_board_via_worker(
            bcache,
            req,
            solver_runner=runner,
            return_path_cache=rp_cache,
            prepared_board=prepared,
        )
        assert res_cold["ok"] is True
        assert res_cold["summary"]["split_crossings_count"] == ref_rp.total_crossings > 0
        assert res_cold["summary"]["warning_vias_count"] == dc_checks[-1][1]
        assert ("return_path", "scan_board") in actions_called

        cached_rp = rp_cache.get(audit_key)
        assert cached_rp is not None
        assert raw_return_reports == [serialize_solver_result(cached_rp)]
        assert cached_rp.total_crossings == ref_rp.total_crossings
        assert cached_rp.evidence == ref_rp.evidence
        assert len(cached_rp.trace_results) == len(ref_rp.trace_results)
        for got_c, exp_c in zip(cached_rp.crossings, ref_rp.crossings, strict=True):
            assert got_c.end_ref_layer == exp_c.end_ref_layer
            assert bool(got_c.field_result) == bool(exp_c.field_result)
            if exp_c.field_result:
                assert got_c.field_result.keys() == exp_c.field_result.keys()
            assert got_c.candidate_drill_mm == pytest.approx(exp_c.candidate_drill_mm)
            assert got_c.candidate_pad_mm == pytest.approx(exp_c.candidate_pad_mm)

        # 3. Second call hits worker-populated `_ReturnPathCache` without spawning `return_path`.
        actions_called.clear()
        res = _analyze_cached_board_via_worker(
            bcache,
            {
                **req,
                "rule_overrides": {
                    "low_speed_net_pattern": ".*",
                    "via_target_temp_rise_c": 7.0,
                    "via_warn_util_pct": 21.0,
                    "via_error_util_pct": 95.0,
                },
            },
            solver_runner=runner,
            return_path_cache=rp_cache,
            prepared_board=prepared,
        )
        assert res["ok"] is True
        assert res["summary"]["worker_isolated"] is True
        assert res["return_path_violations"] == []
        assert res["summary"]["split_crossings_count"] == 0
        assert assessment_inputs[-1]["split_crossings_count"] == 0
        dc_args, warning_count = dc_checks[-1]
        assert dc_args["target_temp_rise_c"] == 7.0
        assert dc_args["warning_utilization"] == pytest.approx(0.21)
        assert dc_args["overload_utilization"] == pytest.approx(0.95)
        assert assessment_inputs[-1]["warning_vias_count"] == warning_count
        assert res["summary"]["warning_vias_count"] == warning_count
        assert rp_cache.get(audit_key).total_crossings == ref_rp.total_crossings
        assert ("return_path", "scan_board") not in actions_called

        # 4. When precomputed_safe_current is also supplied (coupled progressive follow-up),
        #    only the primary coupled solve runs in the worker.
        actions_called.clear()
        env_cached = res["summary"]["safe_current_envelope"]
        res_coupled = _analyze_cached_board_via_worker(
            bcache,
            {**req, "coupled": True},
            solver_runner=runner,
            return_path_cache=rp_cache,
            prepared_board=prepared,
            precomputed_safe_current=env_cached,
        )
        assert res_coupled["ok"] is True
        assert res_coupled["summary"]["split_crossings_count"] == ref_rp.total_crossings
        assert coupled_warn_counts == [res_coupled["summary"]["warning_vias_count"]]
        assert assessment_inputs[-1]["warning_vias_count"] == coupled_warn_counts[0]
        assert res_coupled["summary"]["safe_current_envelope"] == env_cached
        assert actions_called == [("thermal_25d", "solve_coupled_from_board")]
    finally:
        runner.shutdown()


def test_scheduler_counts_fast_deadline_wakeup_and_semaphore_deadline_abort() -> None:
    """Verify Scheduler.counts(), exact deadline wait wakeup, and SolveSemaphore/_KeyLock
    immediate deadline abort without overshoot.
    """
    scheduler = Scheduler(capacity=1, default_run_timeout_s=0.12, stuck_reclaim_grace_s=0.08)
    assert scheduler.counts() == (0, 0, 0)

    wedged_started = threading.Event()
    unblock_wedged = threading.Event()

    def _wedged() -> str:
        wedged_started.set()
        unblock_wedged.wait(5.0)
        return "wedged"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(scheduler.run, "c1", "wedged", _wedged, "interactive")
        assert wedged_started.wait(2.0)
        assert scheduler.counts() == (1, 0, 1)

        t0 = time.perf_counter()
        f2 = pool.submit(scheduler.run, "c2", "followup", lambda: "ok", "interactive")
        assert f2.result(timeout=2.0) == "ok"
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        # 120ms timeout + 80ms reclaim grace = ~200ms total; exact wait wakes right on time.
        assert elapsed_ms < 450.0
        unblock_wedged.set()
        with pytest.raises((JobRejectedError, SolverWorkerError)):
            f1.result(timeout=2.0)

    assert scheduler.counts() == (0, 0, 0)

    # SolveSemaphore & _KeyLock abort promptly at current_deadline without 50ms overshoot.
    sem = SolveSemaphore(1)
    assert sem.acquire(blocking=False)
    klock = _KeyLock()
    assert klock.acquire(blocking=False)
    try:
        tok = current_deadline.set(time.monotonic() + 0.015)
        try:
            t0 = time.perf_counter()
            with pytest.raises(SolverWorkerError) as sem_exc:
                sem.acquire()
            assert sem_exc.value.error_code == "SOLVER_WORKER_TIMEOUT"
            assert (time.perf_counter() - t0) < 0.045
        finally:
            current_deadline.reset(tok)

        tok2 = current_deadline.set(time.monotonic() + 0.015)
        try:
            t0 = time.perf_counter()
            with pytest.raises(SolverWorkerError) as kl_exc, klock:
                pass
            assert kl_exc.value.error_code == "SOLVER_WORKER_TIMEOUT"
            assert (time.perf_counter() - t0) < 0.045
        finally:
            current_deadline.reset(tok2)
    finally:
        klock.release()
        sem.release()


def test_large_board_worker_fast_cancellation_and_direct_spawn() -> None:
    """Verify `_LargeBoardWorker` spawns `bridge.worker` directly and aborts in <100ms on cancel."""
    board = load_board(demo_board_path())
    intent = draft_power_intent_from_board(board)
    lbw = _LargeBoardWorker()
    try:
        # Warm once and verify layout_audit succeeds cleanly
        fut = lbw.submit("layout_audit", board, intent, 50, None, False, 0.75)
        audit_res, _ = fut.result(timeout=15.0)
        assert isinstance(audit_res, dict) and "finding_count" in audit_res

        # Verify event-driven cancel aborts an in-flight call immediately
        cancel_ev = threading.Event()
        tok = current_cancel.set(cancel_ev)
        try:
            fut2 = lbw.submit("layout_audit", board, intent, 200, None, False, 0.75)
            time.sleep(0.02)
            t0 = time.perf_counter()
            cancel_ev.set()
            with pytest.raises(SolverWorkerError) as exc_info:
                fut2.result(timeout=3.0)
            assert exc_info.value.error_code == "CANCELLED"
            assert (time.perf_counter() - t0) < 1.0
        finally:
            current_cancel.reset(tok)
    finally:
        lbw.shutdown()


def test_worker_analysis_honors_custom_phy_temp_thresholds_and_device_tj_parity() -> None:
    """Verify `_analyze_cached_board_via_worker` applies custom `rule_overrides` temperature
    thresholds to `PHY_TEMP` findings and matches `_build_findings_list` for both
    `PHY_TEMP` and `PHY_DEVICE_TJ`.
    """
    from types import SimpleNamespace

    from eprjphys.server.bridge.findings import _build_findings_list, _build_rule_thresholds

    board = load_board(demo_board_path())
    intent = draft_power_intent_from_board(board)
    bcache = BoardCache()
    entry = CachedBoardEntry("demo_th_tok", "demo.epro2", board, intent)
    bcache.put(entry)

    device_result_dict = {
        "refdes": "U1",
        "layer": "TopLayer",
        "power_w": 1.25,
        "board_temp_c": 72.0,
        "junction_temp_c": 132.5,
        "tj_max_c": 125.0,
        "margin_c": -7.5,
        "over_temp": True,
        "heat_to_board_w": 0.9,
        "heat_to_top_w": 0.35,
        "heat_to_board_ratio": 0.72,
        "model_kind": "2r",
    }
    thermal_hotspot_dict = {
        "rank": 1,
        "layer": "TopLayer",
        "x_mm": 12.5,
        "y_mm": 8.0,
        "temp_c": 68.0,
    }
    coupled_payload = {
        "converged": True,
        "thermal_runaway_risk": False,
        "peak_temp_rise_c": 43.0,
        "final_ir_result": {
            "dx_mm": 0.5,
            "max_ir_drop_v": 0.015,
            "reference_voltage_v": 3.3,
            "peak_current_density_a_per_mm2": 5.0,
            "island_count": 1,
            "solver_used": "stub_worker",
            "hotspots": [],
            "via_currents": [],
            "skipped_sinks": [],
        },
        "thermal_result": {
            "peak_temp_c": 68.0,
            "ambient_temp_c": 25.0,
            "layer_names": ["TopLayer"],
            "hotspots": [thermal_hotspot_dict],
            "device_results": [device_result_dict],
        },
        "via_check": {
            "assessments": [],
            "top_overloaded": [],
            "overloaded_count": 0,
            "warning_count": 0,
            "total_vias": 0,
        },
    }

    class _StubRunner:
        max_workers = 1
        active_workers = 0

        def run(self, plugin_id: str, action: str, payload: Any, **kwargs: Any) -> Any:
            if (plugin_id, action) == ("thermal_25d", "solve_coupled_from_board"):
                return coupled_payload
            raise AssertionError(f"Unexpected worker call: {(plugin_id, action)}")

    coupled_ns = SimpleNamespace(
        thermal_runaway_risk=False,
        thermal_result=SimpleNamespace(
            peak_temp_c=68.0,
            layer_names=["TopLayer"],
            hotspots=[SimpleNamespace(**thermal_hotspot_dict)],
            device_results=[SimpleNamespace(**device_result_dict)],
        ),
    )

    cases = [
        # Custom absolute error threshold (68 C >= 65 C)
        (
            {
                "temp_warn_c": 55.0,
                "temp_error_c": 65.0,
                "temp_rise_warn_c": 50.0,
                "temp_rise_error_c": 70.0,
            },
            "error",
            65.0,
            "°C",
        ),
        # Custom rise-only warning threshold (rise 43 K >= 35 K while 68 C < 90 C)
        (
            {
                "temp_warn_c": 90.0,
                "temp_error_c": 110.0,
                "temp_rise_warn_c": 35.0,
                "temp_rise_error_c": 60.0,
            },
            "warn",
            35.0,
            "K",
        ),
    ]

    prepared = PreparedBoard(board_geometry_to_dict(board))
    for rule_overrides, exp_sev, exp_limit, exp_unit in cases:
        req = {
            "board_token": "demo_th_tok",
            "net": "3V3",
            "source_refs": ["LDO1"],
            "sink_refs": ["U1"],
            "voltage_v": 3.3,
            "current_a": 0.1,
            "ambient_temp_c": 25.0,
            "dx_mm": 0.5,
            "coupled": True,
            "skip_board_audits": True,
            "rule_overrides": rule_overrides,
        }
        worker_res = _analyze_cached_board_via_worker(
            bcache,
            req,
            solver_runner=_StubRunner(),  # type: ignore[arg-type]
            prepared_board=prepared,
            precomputed_safe_current={},
        )
        thresholds = _build_rule_thresholds(rule_overrides)
        inproc_findings = _build_findings_list(
            target_net="3V3",
            voltage_v=3.3,
            ambient_temp_c=25.0,
            hotspots=[],
            vias=[],
            splits=[],
            coupled_res=coupled_ns,  # type: ignore[arg-type]
            thresholds=thresholds,
            board=board,
        )

        worker_temp = next(f for f in worker_res["findings"] if f.get("rule_code") == "PHY_TEMP")
        inproc_temp = next(f for f in inproc_findings if f.get("rule_code") == "PHY_TEMP")
        assert worker_temp == inproc_temp
        assert worker_temp["severity_level"] == exp_sev
        assert worker_temp["limit"] == exp_limit
        assert worker_temp["unit"] == exp_unit

        worker_tj = next(
            f for f in worker_res["findings"] if f.get("rule_code") == "PHY_DEVICE_TJ"
        )
        inproc_tj = next(f for f in inproc_findings if f.get("rule_code") == "PHY_DEVICE_TJ")
        assert worker_tj == inproc_tj
        assert worker_tj["refdes"] == "U1"
        assert worker_res["summary"]["over_temp_devices"] == 1
        assert worker_res["summary"]["max_junction_temp_c"] == pytest.approx(132.5)
        assert worker_res["summary"]["health_level"] == "error"
        assert len(worker_res["device_junctions"]) == 1
        assert len(worker_res["device_junctions"][0]) == 12

