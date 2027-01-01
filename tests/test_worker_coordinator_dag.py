"""Tests for plugin contract, terminable worker isolation, request coordinator, and DAG planner."""

from __future__ import annotations

import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.mcp.design_plan import (
    DesignPlanError,
    DesignPlanRunner,
    compile_plan,
    resolve_step_references,
)
from eprjphys.server.coordinator import (
    CoordinatorError,
    RequestCoordinator,
    detect_upstream_pressure,
)
from eprjphys.solvers import worker_runner
from eprjphys.solvers.plugin_contract import (
    PluginActionError,
    PluginError,
    PluginNotFoundError,
    SolverPlugin,
    SolverPluginRegistry,
    board_geometry_from_dict,
    board_geometry_to_dict,
    create_default_solver_registry,
)
from eprjphys.solvers.worker_runner import (
    MAX_WORKER_INPUT_BYTES,
    MAX_WORKER_OUTPUT_BYTES,
    SolverWorkerError,
    TerminableSolverRunner,
)


def _make_mini_board() -> BoardGeometry:
    """Build a compact deterministic 2-layer board suitable for all 3 built-in solvers."""
    return BoardGeometry(
        name="mini_runtime_test",
        stackup=[
            StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35.0e-6),
            StackupLayer(
                name="Core", index=1, kind="dielectric", thickness_m=1.53e-3, material="FR4"
            ),
            StackupLayer(name="BottomLayer", index=2, kind="copper", thickness_m=35.0e-6),
        ],
        nets={
            "VCC_3V3": NetInfo(name="VCC_3V3", is_power=True),
            "GND": NetInfo(name="GND", is_ground=True),
            "CLK_50M": NetInfo(name="CLK_50M", is_high_speed=True),
        },
        polygons=[
            CopperPolygon(
                net="VCC_3V3",
                layer="TopLayer",
                exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)),
            ),
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (8.0, 0.0), (8.0, 10.0), (0.0, 10.0)),
            ),
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((12.0, 0.0), (20.0, 0.0), (20.0, 10.0), (12.0, 10.0)),
            ),
        ],
        traces=[
            TraceSegment(
                net="CLK_50M",
                layer="TopLayer",
                start_mm=(2.0, 5.0),
                end_mm=(18.0, 5.0),
                width_mm=0.2,
            ),
        ],
        vias=[
            Via(
                net="VCC_3V3",
                x_mm=10.0,
                y_mm=5.0,
                drill_mm=0.3,
                pad_mm=0.6,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            ),
        ],
        pads=[
            Pad(
                refdes="U1",
                pin="1",
                net="VCC_3V3",
                layer="TopLayer",
                x_mm=2.0,
                y_mm=5.0,
                width_mm=2.0,
                height_mm=2.0,
            ),
            Pad(
                refdes="U2",
                pin="1",
                net="VCC_3V3",
                layer="TopLayer",
                x_mm=18.0,
                y_mm=5.0,
                width_mm=2.0,
                height_mm=2.0,
            ),
        ],
        outline=BoardOutline(
            exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 10.0), (0.0, 10.0)),
        ),
        layer_id_to_name={1: "TopLayer", 2: "BottomLayer"},
    )


def _write_test_plugin_module(tmp_path: Path) -> tuple[str, dict[str, str]]:
    """Create an importable helper plugin module for worker subprocess edge-case tests."""
    mod_name = "test_runtime_probe_plugin"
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


class ProbePlugin:
    _META = PluginMetadata(id="probe", version="0.1.0", display_name="Runtime Probe Plugin")

    @property
    def metadata(self) -> PluginMetadata:
        return self._META

    def execute(self, action: str, payload: Mapping[str, Any]) -> Any:
        if action == "echo":
            # Emit stray print to prove stdout JSON envelope stays clean.
            print("stray diagnostic output from plugin")
            return {"echo": payload.get("msg"), "count": payload.get("count", 0)}
        if action == "sleep":
            time.sleep(float(payload.get("seconds", 0.5)))
            return {"slept": True}
        if action == "hang":
            while True:
                pass
        if action == "huge":
            size = int(payload.get("bytes", 2_000_000))
            return {"blob": "x" * size}
        if action == "crash":
            sys.stderr.write("fatal probe crash\\n")
            sys.stderr.flush()
            os._exit(int(payload.get("code", 42)))
        if action == "corrupt_stdout":
            sys.__stdout__.write("NOT VALID JSON")
            sys.__stdout__.flush()
            os._exit(0)
        raise ValueError(f"Unknown probe action: {action}")


def register_plugins(registry: SolverPluginRegistry) -> None:
    registry.register(ProbePlugin())
""",
        encoding="utf-8",
    )
    existing_pp = os.environ.get("PYTHONPATH", "")
    new_pp = str(tmp_path) if not existing_pp else f"{tmp_path}{os.pathsep}{existing_pp}"
    return mod_name, {"PYTHONPATH": new_pp}


# ---------------------------------------------------------------------------
# 1. Solver Plugin Contract Tests
# ---------------------------------------------------------------------------


def test_plugin_contract_registry_and_builtin_solvers() -> None:
    registry = create_default_solver_registry()
    metas = registry.list_plugins()
    assert [m.id for m in metas] == ["dc_ir_25d", "return_path", "thermal_25d"]
    assert isinstance(registry.get("dc_ir_25d"), SolverPlugin)

    board = _make_mini_board()
    roundtripped = board_geometry_from_dict(board_geometry_to_dict(board))
    assert roundtripped.name == board.name
    assert len(roundtripped.polygons) == len(board.polygons)
    assert roundtripped.layer_id_to_name == {1: "TopLayer", 2: "BottomLayer"}

    ir_res = registry.execute(
        "dc_ir_25d",
        "solve_from_board",
        {
            "board": board,
            "net": "VCC_3V3",
            "source_refs": ["U1"],
            "sink_refs": ["U2"],
            "v_source": 3.3,
            "total_current_a": 1.0,
            "dx_mm": 1.0,
        },
    )
    assert ir_res.max_ir_drop_v > 0.0
    assert ir_res.active_cell_count > 0

    th_res = registry.execute(
        "thermal_25d",
        "solve_coupled_from_board",
        {
            "board": board,
            "net": "VCC_3V3",
            "source_refs": ["U1"],
            "sink_refs": ["U2"],
            "v_source": 3.3,
            "total_current_a": 1.0,
            "dx_mm": 2.0,
            "max_iter": 5,
        },
    )
    assert th_res.peak_temp_c >= 25.0

    rp_res = registry.execute("return_path", "scan_board", {"board": board})
    assert rp_res.total_crossings >= 1
    assert not rp_res.passed

    with pytest.raises(PluginNotFoundError) as missing_exc:
        registry.get("does_not_exist")
    assert missing_exc.value.error_code == "PLUGIN_NOT_FOUND"

    with pytest.raises(PluginActionError) as action_exc:
        registry.execute("dc_ir_25d", "unsupported_action", {})
    assert action_exc.value.error_code == "PLUGIN_ACTION_UNSUPPORTED"

    with pytest.raises(PluginError) as dup_exc:
        registry.register(registry.get("dc_ir_25d"))
    assert dup_exc.value.error_code == "PLUGIN_ALREADY_REGISTERED"

    custom_reg = SolverPluginRegistry()
    with pytest.raises(TypeError):
        custom_reg.register(object())  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. Terminable Subprocess Worker Isolation Tests
# ---------------------------------------------------------------------------


def test_worker_runner_executes_real_solvers_in_subprocess() -> None:
    runner = TerminableSolverRunner(default_timeout_ms=15_000)
    board_dict = board_geometry_to_dict(_make_mini_board())

    ir_val = runner.run(
        "dc_ir_25d",
        "solve_from_board",
        {
            "board": board_dict,
            "net": "VCC_3V3",
            "source_refs": ["U1"],
            "sink_refs": ["U2"],
            "v_source": 3.3,
            "total_current_a": 1.0,
            "dx_mm": 1.0,
        },
    )
    assert ir_val["max_ir_drop_v"] > 0.0
    assert ir_val["active_cell_count"] > 0
    assert runner.active_workers == 0

    rp_val = runner.run("return_path", "scan_board", {"board": board_dict})
    assert rp_val["passed"] is False
    assert rp_val["total_crossings"] >= 1
    assert runner.active_workers == 0


def test_worker_runner_hard_kills_hung_infinite_loop_on_timeout(tmp_path: Path) -> None:
    mod_name, extra_env = _write_test_plugin_module(tmp_path)
    runner = TerminableSolverRunner(
        plugin_modules=(mod_name,),
        extra_env=extra_env,
        default_timeout_ms=5_000,
    )

    with pytest.raises(SolverWorkerError) as exc_info:
        runner.run("probe", "hang", {}, timeout_ms=400)

    assert exc_info.value.error_code == "SOLVER_WORKER_TIMEOUT"
    assert runner.active_workers == 0


def test_worker_runner_concurrency_cap_and_release_after_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod_name, extra_env = _write_test_plugin_module(tmp_path)
    runner = TerminableSolverRunner(
        max_workers=2,
        plugin_modules=(mod_name,),
        extra_env=extra_env,
        default_timeout_ms=10_000,
    )

    both_active = threading.Event()
    reads_lock = threading.Lock()
    active_reads = 0
    orig_read_resp = worker_runner.read_persistent_response

    def _signal_read(*args: Any, **kwargs: Any) -> bytes:
        nonlocal active_reads
        with reads_lock:
            active_reads += 1
            if active_reads == 2:
                both_active.set()
        return orig_read_resp(*args, **kwargs)

    results: list[Any] = []
    errors: list[BaseException] = []

    def _run_slow() -> None:
        try:
            results.append(runner.run("probe", "sleep", {"seconds": 0.6}, timeout_ms=5_000))
        except BaseException as exc:
            errors.append(exc)

    with monkeypatch.context() as mp:
        mp.setattr(worker_runner, "read_persistent_response", _signal_read)
        t1 = threading.Thread(target=_run_slow)
        t2 = threading.Thread(target=_run_slow)
        t1.start()
        t2.start()

        # Wait until both worker slots are actively occupied.
        assert both_active.wait(timeout=5.0)
        assert runner.active_workers == 2

        with pytest.raises(SolverWorkerError) as busy_exc:
            runner.run("probe", "echo", {"msg": "third"}, timeout_ms=5_000)
        assert busy_exc.value.error_code == "SOLVER_WORKER_BUSY"

        t1.join(timeout=10.0)
        t2.join(timeout=10.0)
    assert not errors
    assert len(results) == 2
    assert runner.active_workers == 0

    # Once previous workers exited and were reaped, a new call succeeds cleanly.
    echo = runner.run("probe", "echo", {"msg": "after-release", "count": 7}, timeout_ms=5_000)
    assert echo == {"echo": "after-release", "count": 7}


def test_worker_runner_input_and_output_size_limits_and_validation(tmp_path: Path) -> None:
    mod_name, extra_env = _write_test_plugin_module(tmp_path)
    runner = TerminableSolverRunner(
        plugin_modules=(mod_name,),
        extra_env=extra_env,
        default_timeout_ms=10_000,
    )

    # Timeout validation (reject bool, float, <=0, >max_timeout_ms).
    for bad_timeout in (0, -10, 15_001, True, 1.5, "1000"):
        with pytest.raises(SolverWorkerError) as to_exc:
            runner.run("probe", "echo", {}, timeout_ms=bad_timeout)  # type: ignore[arg-type]
        assert to_exc.value.error_code == "INVALID_WORKER_TIMEOUT"

    # Input size cap (> 8_000_000 UTF-8 bytes) fails before spawning.
    with pytest.raises(SolverWorkerError) as in_exc:
        runner.run("probe", "echo", {"blob": "a" * (MAX_WORKER_INPUT_BYTES + 100)})
    assert in_exc.value.error_code == "SOLVER_INPUT_SIZE_LIMIT"
    assert runner.active_workers == 0

    # Output size cap (> 1_800_000 UTF-8 bytes) enforced in real worker subprocess.
    with pytest.raises(SolverWorkerError) as out_exc:
        runner.run("probe", "huge", {"bytes": MAX_WORKER_OUTPUT_BYTES + 10_000}, timeout_ms=10_000)
    assert out_exc.value.error_code == "SOLVER_RESULT_SIZE_LIMIT"
    assert runner.active_workers == 0

    # Unexpected non-zero exit code -> SOLVER_WORKER_EXIT:<code>.
    with pytest.raises(SolverWorkerError) as exit_exc:
        runner.run("probe", "crash", {"code": 42}, timeout_ms=5_000)
    assert exit_exc.value.error_code == "SOLVER_WORKER_EXIT:42"
    assert runner.active_workers == 0

    # Invalid stdout JSON envelope -> SOLVER_WORKER_INVALID_RESULT.
    with pytest.raises(SolverWorkerError) as inv_exc:
        runner.run("probe", "corrupt_stdout", {}, timeout_ms=5_000)
    assert inv_exc.value.error_code == "SOLVER_WORKER_INVALID_RESULT"
    assert runner.active_workers == 0

    # Missing worker module fails hard with NO in-process fallback.
    missing_runner = TerminableSolverRunner(worker_module="eprjphys.solvers.nonexistent_worker_mod")
    with pytest.raises(SolverWorkerError) as pkg_exc:
        missing_runner.run("dc_ir_25d", "solve", {})
    assert pkg_exc.value.error_code == "SOLVER_WORKER_NOT_PACKAGED"


# ---------------------------------------------------------------------------
# 3. RequestCoordinator Tests
# ---------------------------------------------------------------------------


def test_coordinator_single_flight_coalescing_and_deepcopy_isolation() -> None:
    coord = RequestCoordinator(interval_ms=0, cache_ttl_ms=60_000)
    call_count = 0
    call_lock = threading.Lock()
    release_evt = threading.Event()
    entered_evt = threading.Event()

    def _fetch() -> dict[str, Any]:
        nonlocal call_count
        with call_lock:
            call_count += 1
        entered_evt.set()
        release_evt.wait(timeout=5.0)
        return {"ok": True, "items": [{"id": 1, "tags": ["a"]}]}

    callers_started = 0
    callers_lock = threading.Lock()
    all_callers_started = threading.Event()

    def _caller(idx: int) -> dict[str, Any]:
        nonlocal callers_started
        with callers_lock:
            callers_started += 1
            if callers_started == 5:
                all_callers_started.set()
        res = coord.execute("shared-key", _fetch)
        # Mutate caller's returned object aggressively to prove cross-caller & cache isolation.
        res["items"][0]["tags"].append(f"mutated-by-{idx}")
        res["extra"] = idx
        return res

    with ThreadPoolExecutor(max_workers=5) as pool:
        futs = [pool.submit(_caller, i) for i in range(5)]
        assert entered_evt.wait(timeout=5.0)
        assert all_callers_started.wait(timeout=5.0)
        release_evt.set()
        outputs = [f.result(timeout=5.0) for f in futs]

    assert call_count == 1
    for i, out in enumerate(outputs):
        assert out["items"][0]["tags"] == ["a", f"mutated-by-{i}"]

    # Subsequent cached read must still hold pristine unmutated value.
    cached = coord.execute("shared-key", _fetch)
    assert cached == {"ok": True, "items": [{"id": 1, "tags": ["a"]}]}
    assert call_count == 1


def test_coordinator_bounded_fifo_cache_and_ttl() -> None:
    fake_now = [100.0]
    coord = RequestCoordinator(
        interval_ms=0,
        cache_ttl_ms=5_000,
        max_cache_entries=128,
        clock=lambda: fake_now[0],
    )

    for i in range(135):
        val = coord.execute(f"k-{i}", lambda idx=i: {"idx": idx})
        assert val == {"idx": i}
    assert coord.cache_size == 128

    # Earliest 7 entries (k-0..k-6) were FIFO-evicted; k-7..k-134 remain cached.
    recomputed = False

    def _recompute() -> dict[str, int]:
        nonlocal recomputed
        recomputed = True
        return {"idx": 999}

    assert coord.execute("k-7", _recompute) == {"idx": 7}
    assert not recomputed
    assert coord.execute("k-0", _recompute) == {"idx": 999}
    assert recomputed

    # Advance clock past TTL -> entry expires.
    fake_now[0] += 6.0
    assert coord.cache_size == 0


def test_coordinator_serial_pacing_completion_to_start_and_queue_limits() -> None:
    # Verify completion-to-start spacing holds serial gate until fn finishes.
    fake_now = [100.0]
    b_queued = threading.Event()
    b_pace_checked = threading.Event()

    def _pacing_clock() -> float:
        if len(coord._queue) == 2:
            b_queued.set()
        if fake_now[0] == 100.15:
            b_pace_checked.set()
        return fake_now[0]

    coord = RequestCoordinator(
        interval_ms=80,
        completion_to_start=True,
        max_pending=8,
        queue_timeout_ms=5_000,
        clock=_pacing_clock,
    )
    events: list[tuple[str, str, float]] = []
    a_started = threading.Event()
    a_release = threading.Event()
    b_started = threading.Event()

    def _work_a() -> dict[str, str]:
        events.append(("a", "start", fake_now[0]))
        a_started.set()
        assert a_release.wait(timeout=5.0)
        events.append(("a", "end", fake_now[0]))
        return {"label": "a"}

    def _work_b() -> dict[str, str]:
        events.append(("b", "start", fake_now[0]))
        b_started.set()
        events.append(("b", "end", fake_now[0]))
        return {"label": "b"}

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(coord.execute, "a", _work_a, use_cache=False)
        assert a_started.wait(timeout=5.0)
        f2 = pool.submit(coord.execute, "b", _work_b, use_cache=False)
        assert b_queued.wait(timeout=5.0)

        with coord._queue_cond:
            fake_now[0] = 100.08
        a_release.set()
        assert f1.result(timeout=5.0) == {"label": "a"}

        # Before interval_ms (80ms) elapses after a_end, b must remain gated.
        with coord._queue_cond:
            fake_now[0] = 100.15
            coord._queue_cond.notify_all()
        assert b_pace_checked.wait(timeout=5.0)
        assert not b_started.is_set()

        # Once the full 80ms completion-to-start interval elapses, b starts immediately.
        with coord._queue_cond:
            fake_now[0] = 100.16
            coord._queue_cond.notify_all()
        assert f2.result(timeout=5.0) == {"label": "b"}

    a_end = next(ts for lbl, kind, ts in events if lbl == "a" and kind == "end")
    b_start = next(ts for lbl, kind, ts in events if lbl == "b" and kind == "start")
    assert b_start - a_end == pytest.approx(0.08)

    # Verify max_pending (QUEUE_FULL) and queue_timeout_ms (QUEUE_TIMEOUT).
    small_now = [200.0]
    p2_queued = threading.Event()

    def _small_clock() -> float:
        if len(small_coord._queue) == 2:
            p2_queued.set()
        return small_now[0]

    small_coord = RequestCoordinator(
        interval_ms=0,
        completion_to_start=True,
        max_pending=2,
        queue_timeout_ms=120,
        clock=_small_clock,
    )
    gate = threading.Event()
    entered = threading.Event()

    def _blocker() -> dict[str, bool]:
        entered.set()
        assert gate.wait(timeout=5.0)
        return {"done": True}

    t1 = threading.Thread(
        target=lambda: small_coord.execute("p1", _blocker, use_cache=False),
    )
    t1.start()
    assert entered.wait(timeout=5.0)

    q_err: list[CoordinatorError] = []

    def _waiter() -> None:
        try:
            small_coord.execute("p2", lambda: {"done": True}, use_cache=False)
        except CoordinatorError as exc:
            q_err.append(exc)

    t2 = threading.Thread(target=_waiter)
    t2.start()

    assert p2_queued.wait(timeout=5.0)
    assert small_coord.pending_count == 2

    with pytest.raises(CoordinatorError) as full_exc:
        small_coord.execute("p3", lambda: {"done": True}, use_cache=False)
    assert full_exc.value.error_code == "QUEUE_FULL"

    with small_coord._queue_cond:
        small_now[0] += 0.2
        small_coord._queue_cond.notify_all()

    t2.join(timeout=5.0)
    assert len(q_err) == 1
    assert q_err[0].error_code == "QUEUE_TIMEOUT"

    gate.set()
    t1.join(timeout=5.0)
    assert small_coord.pending_count == 0


def test_coordinator_upstream_pressure_cooldown_no_cache_no_retry() -> None:
    fake_now = [10.0]
    coord = RequestCoordinator(
        interval_ms=0,
        cooldown_base_ms=5_000,
        cooldown_max_ms=60_000,
        clock=lambda: fake_now[0],
    )

    # Seed one cached entry before pressure hits.
    assert coord.execute("cached-key", lambda: {"ok": True, "v": 1}) == {"ok": True, "v": 1}

    # Pressure detection covers 418, 429, CloudWAF, RATE_LIMITED, too many requests.
    assert detect_upstream_pressure({"status": 429}) is not None
    assert detect_upstream_pressure({"result": {"code": 418}}) is not None
    assert detect_upstream_pressure({"error": "Blocked by CloudWAF"}) is not None
    assert detect_upstream_pressure(RuntimeError("Too Many Requests from upstream")) is not None

    invocations = 0

    def _rate_limited() -> dict[str, Any]:
        nonlocal invocations
        invocations += 1
        return {"ok": False, "status": 429, "error": "HTTP 429 Too Many Requests"}

    with pytest.raises(CoordinatorError) as rl_exc:
        coord.execute("pressured-key", _rate_limited)
    assert rl_exc.value.error_code == "RATE_LIMITED"
    assert invocations == 1
    assert coord.cooldown_until > fake_now[0]

    # Immediate retry does NOT invoke upstream and fails with RATE_LIMITED.
    with pytest.raises(CoordinatorError) as cd_exc:
        coord.execute("other-key", _rate_limited)
    assert cd_exc.value.error_code == "RATE_LIMITED"
    assert cd_exc.value.invoked is False
    assert cd_exc.value.retry_after_ms is not None and cd_exc.value.retry_after_ms > 0
    assert invocations == 1

    # Already-cached key still serves during cooldown.
    assert coord.execute("cached-key", _rate_limited) == {"ok": True, "v": 1}
    assert invocations == 1

    # After cooldown elapses, pressured-key was NOT cached so it executes fresh.
    fake_now[0] += 6.0
    assert coord.execute("pressured-key", lambda: {"ok": True, "fresh": True}) == {
        "ok": True,
        "fresh": True,
    }


# ---------------------------------------------------------------------------
# 4. Declarative DAG Planner & Safe Resume Tests
# ---------------------------------------------------------------------------


def test_dag_compile_waves_plan_hash_and_reference_resolution() -> None:
    plan_a = compile_plan(
        {
            "target_document_uuid": "doc-123",
            "steps": [
                {
                    "id": "inspect",
                    "tool": "eprjphys_inspect",
                    "arguments": {"path": "a.eprj3"},
                    "read_only": True,
                },
                {
                    "id": "ir",
                    "tool": "eprjphys_power_solve",
                    "arguments": {
                        "board_token": "${steps.inspect.board_token}",
                        "rail": "${steps.inspect.rails[0].net}",
                        "label": "net-${steps.inspect.rails[0].net}",
                    },
                    "read_only": True,
                },
                {
                    "id": "ret",
                    "tool": "eprjphys_return_path",
                    "arguments": {"board_token": "${steps.inspect.board_token}"},
                    "read_only": True,
                },
                {
                    "id": "patch",
                    "tool": "eprjphys_patch",
                    "depends_on": ["ir", "ret"],
                    "arguments": {"hotspots": "${steps.ir.hotspots}"},
                    "read_only": False,
                },
            ],
        }
    )

    assert plan_a.waves == (("inspect",), ("ir", "ret"), ("patch",))
    assert plan_a.order == ("inspect", "ir", "ret", "patch")
    assert len(plan_a.plan_hash) == 64
    assert plan_a.plan_id == f"plan-{plan_a.plan_hash[:12]}"
    assert all(s.arguments["target_document_uuid"] == "doc-123" for s in plan_a.steps)

    # Identical plan with reordered argument keys produces identical canonical plan_hash.
    plan_b = compile_plan(
        {
            "target_document_uuid": "doc-123",
            "steps": [
                {
                    "id": "inspect",
                    "tool": "eprjphys_inspect",
                    "arguments": {"path": "a.eprj3"},
                    "read_only": True,
                },
                {
                    "id": "ir",
                    "tool": "eprjphys_power_solve",
                    "arguments": {
                        "label": "net-${steps.inspect.rails[0].net}",
                        "rail": "${steps.inspect.rails[0].net}",
                        "board_token": "${steps.inspect.board_token}",
                    },
                    "read_only": True,
                },
                {
                    "id": "ret",
                    "tool": "eprjphys_return_path",
                    "arguments": {"board_token": "${steps.inspect.board_token}"},
                    "read_only": True,
                },
                {
                    "id": "patch",
                    "tool": "eprjphys_patch",
                    "depends_on": ["ret", "ir"],
                    "arguments": {"hotspots": "${steps.ir.hotspots}"},
                    "read_only": False,
                },
            ],
        }
    )
    assert plan_a.plan_hash == plan_b.plan_hash

    # Reference resolution preserves native JSON types for full-string refs and formats scalars.
    resolved = resolve_step_references(
        {
            "count": "${steps.s1.meta.count}",
            "first": "${steps.s1.items[1].name}",
            "banner": "item=${steps.s1.items[0].name}#${steps.s1.meta.count}",
        },
        {"s1": {"meta": {"count": 42}, "items": [{"name": "alpha"}, {"name": "beta"}]}},
    )
    assert resolved == {"count": 42, "first": "beta", "banner": "item=alpha#42"}

    # Non-scalar embedded interpolation rejected.
    with pytest.raises(DesignPlanError) as type_exc:
        resolve_step_references("bad-${steps.s1.meta}", {"s1": {"meta": {"a": 1}}})
    assert type_exc.value.error_code == "STEP_REFERENCE_TYPE"

    # Missing path rejected.
    with pytest.raises(DesignPlanError) as miss_exc:
        resolve_step_references("${steps.s1.missing_key}", {"s1": {"ok": True}})
    assert miss_exc.value.error_code == "STEP_REFERENCE_MISSING"


def test_dag_compile_rejects_cycles_unknown_refs_and_forbidden_segments() -> None:
    # Cycle detection.
    with pytest.raises(DesignPlanError) as cyc_exc:
        compile_plan(
            [
                {"id": "a", "tool": "t1", "depends_on": ["b"]},
                {"id": "b", "tool": "t2", "depends_on": ["a"]},
            ]
        )
    assert cyc_exc.value.error_code == "STEP_DEPENDENCY_CYCLE"

    # Unknown step reference.
    with pytest.raises(DesignPlanError) as unk_exc:
        compile_plan(
            [{"id": "a", "tool": "t1", "arguments": {"x": "${steps.ghost.val}"}}]
        )
    assert unk_exc.value.error_code == "STEP_REFERENCE_UNKNOWN"

    # Forbidden dunder / prototype-pollution path segments blocked at compile time AND runtime.
    for bad_seg in ("__proto__", "prototype", "constructor", "__class__", "__dict__"):
        with pytest.raises(DesignPlanError) as forb_exc:
            compile_plan(
                [
                    {"id": "s1", "tool": "t1", "read_only": True},
                    {"id": "s2", "tool": "t2", "arguments": {"x": f"${{steps.s1.{bad_seg}}}"}},
                ]
            )
        assert forb_exc.value.error_code == "STEP_REFERENCE_FORBIDDEN"

        with pytest.raises(DesignPlanError) as rt_forb:
            resolve_step_references(f"${{steps.s1.{bad_seg}}}", {"s1": {bad_seg: "pwned"}})
        assert rt_forb.value.error_code == "STEP_REFERENCE_FORBIDDEN"

    # Malformed reference syntax.
    with pytest.raises(DesignPlanError) as mal_exc:
        compile_plan([{"id": "s1", "tool": "t1", "arguments": {"x": "${steps.s1.unclosed"}}])
    assert mal_exc.value.error_code == "STEP_REFERENCE_INVALID"

    # Denied tool & unsafe on_failure='continue' on write.
    for denied in ("eprjphys_plan_run", "eprjphys_plan_resume"):
        with pytest.raises(DesignPlanError) as deny_exc:
            compile_plan([{"id": "s1", "tool": denied}])
        assert deny_exc.value.error_code == "STEP_TOOL_DENIED"

    with pytest.raises(DesignPlanError) as cont_exc:
        compile_plan(
            [{"id": "s1", "tool": "write_tool", "on_failure": "continue", "read_only": False}]
        )
    assert cont_exc.value.error_code == "STEP_CONTINUE_NOT_SAFE"


def test_dag_runner_persistent_jsonl_and_safe_resume(tmp_path: Path) -> None:
    runner = DesignPlanRunner(run_dir=tmp_path / "runs")
    log_path = tmp_path / "custom_run.jsonl"

    plan = compile_plan(
        {
            "plan_id": "resume-demo",
            "steps": [
                {"id": "fetch", "tool": "read_board", "arguments": {"id": 1}, "read_only": True},
                {
                    "id": "solve",
                    "tool": "run_solver",
                    "arguments": {"token": "${steps.fetch.token}"},
                    "read_only": True,
                },
                {
                    "id": "report",
                    "tool": "make_report",
                    "arguments": {"drop": "${steps.solve.drop_mv}"},
                    "read_only": True,
                },
            ],
        }
    )

    calls: list[tuple[str, dict[str, Any]]] = []
    fail_solve_once = [True]

    def _exec(tool: str, args: dict[str, Any]) -> dict[str, Any]:
        calls.append((tool, args))
        if tool == "read_board":
            return {"ok": True, "token": "tok-abc"}
        if tool == "run_solver":
            if fail_solve_once[0]:
                fail_solve_once[0] = False
                return {
                    "ok": False,
                    "error": "temporary worker busy",
                    "error_code": "SOLVER_WORKER_BUSY",
                }
            return {"ok": True, "drop_mv": 42.5}
        if tool == "make_report":
            return {"ok": True, "summary": f"drop={args['drop']}mV"}
        raise AssertionError(f"Unexpected tool {tool}")

    first = runner.run(plan, _exec, log_path=log_path)
    assert first.status == "failed"
    assert first.steps["fetch"].status == "succeeded"
    assert first.steps["solve"].status == "failed"
    assert first.steps["solve"].retry_safe is True
    assert first.steps["report"].status == "blocked"
    assert log_path.is_file()

    # Resume must NOT re-run 'fetch', only retry 'solve' and run 'report'.
    resumed = runner.resume_run(log_path, _exec)
    assert resumed.status == "completed"
    assert [tool for tool, _ in calls] == [
        "read_board",
        "run_solver",
        "run_solver",
        "make_report",
    ]
    assert resumed.steps["report"].result == {"ok": True, "summary": "drop=42.5mV"}

    # Already-completed run refuses replay.
    with pytest.raises(DesignPlanError) as done_exc:
        runner.resume_run(log_path, _exec)
    assert done_exc.value.error_code == "PLAN_ALREADY_COMPLETED"


def test_dag_runner_refuses_resume_for_uncertain_and_non_retryable_writes(tmp_path: Path) -> None:
    runner = DesignPlanRunner(run_dir=tmp_path)

    # Case 1: Write step fails with retry_safe=False -> resume refused.
    plan_non_retry = compile_plan(
        {
            "plan_id": "write-non-retry",
            "steps": [
                {"id": "apply", "tool": "apply_patch", "arguments": {}, "read_only": False},
            ],
        }
    )
    log_non_retry = tmp_path / "non_retry.jsonl"
    state1 = runner.run(
        plan_non_retry,
        lambda _t, _a: {"ok": False, "error": "partial write", "error_code": "PATCH_PARTIAL"},
        log_path=log_non_retry,
    )
    assert state1.status == "failed"
    assert state1.steps["apply"].retry_safe is False
    with pytest.raises(DesignPlanError) as ref1:
        runner.resume_run(log_non_retry, lambda _t, _a: {"ok": True})
    assert ref1.value.error_code == "PLAN_RECONCILE_REQUIRED"

    # Case 2: Write step throws exception (ambiguous execution) -> uncertain -> resume refused.
    log_uncertain = tmp_path / "uncertain.jsonl"

    def _boom(_t: str, _a: dict[str, Any]) -> Any:
        raise TimeoutError("bridge timed out mid-write")

    state2 = runner.run(plan_non_retry, _boom, log_path=log_uncertain)
    assert state2.status == "uncertain"
    assert state2.steps["apply"].status == "uncertain"
    with pytest.raises(DesignPlanError) as ref2:
        runner.resume_run(log_uncertain, lambda _t, _a: {"ok": True})
    assert ref2.value.error_code == "PLAN_RECONCILE_REQUIRED"

    # Case 3: Crash recovery — simulate a journal truncated right after step_started on a write.
    log_crashed = tmp_path / "crashed_write.jsonl"
    lines = log_uncertain.read_text(encoding="utf-8").splitlines()
    # Keep plan_started + step_started only (drop step_finished + plan_finished).
    kept = [ln for ln in lines if json.loads(ln)["event"] in ("plan_started", "step_started")]
    log_crashed.write_text("\n".join(kept) + "\n", encoding="utf-8")

    _compiled, recovered = runner.load_run(log_crashed)
    assert recovered.status == "uncertain"
    assert recovered.steps["apply"].status == "uncertain"
    assert recovered.steps["apply"].error_code == "PLAN_PROCESS_INTERRUPTED"
    with pytest.raises(DesignPlanError) as ref3:
        runner.resume_run(log_crashed, lambda _t, _a: {"ok": True})
    assert ref3.value.error_code == "PLAN_RECONCILE_REQUIRED"


def test_python_executable_available() -> None:
    assert Path(sys.executable).exists()
