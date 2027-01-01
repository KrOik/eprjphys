"""End-to-end integration tests for transient thermal solve across API, MCP, CLI, and orchestration."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.orchestration.thermal_schemas import ThermalSolveOptions
from eprjphys.orchestration.thermal_study import clear_thermal_study_cache, thermal_trial
from eprjphys.solvers.mesh_25d import BoardDiscretization


def _make_transient_test_board() -> BoardGeometry:
    """Build a small deterministic 2-layer PCB with two active IC packages and a VDD rail."""
    outline = BoardOutline([(0.0, 0.0), (20.0, 0.0), (20.0, 14.0), (0.0, 14.0)])
    stackup = [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("Core", 2, "dielectric", 1.5e-3),
        StackupLayer("BottomLayer", 3, "copper", 35e-6),
    ]
    nets = {
        "VDD": NetInfo("VDD", is_power=True),
        "GND": NetInfo("GND", is_ground=True),
    }
    pads = [
        Pad("U1", "1", "VDD", "TopLayer", 4.0, 7.0, 1.5, 1.5),
        Pad("U1", "2", "GND", "TopLayer", 6.0, 7.0, 1.5, 1.5),
        Pad("U2", "1", "VDD", "TopLayer", 14.0, 7.0, 1.5, 1.5),
        Pad("U2", "2", "GND", "TopLayer", 16.0, 7.0, 1.5, 1.5),
    ]
    traces = [
        TraceSegment("VDD", "TopLayer", (4.0, 7.0), (14.0, 7.0), width_mm=1.2),
        TraceSegment("GND", "TopLayer", (6.0, 7.0), (16.0, 7.0), width_mm=1.2),
    ]
    copper = [
        CopperPolygon("GND", "BottomLayer", [(1.0, 1.0), (19.0, 1.0), (19.0, 13.0), (1.0, 13.0)]),
    ]
    components = [
        Component(
            component_id="comp_u1",
            refdes="U1",
            value="BUCK_IC",
            footprint="QFN-16_4x4mm",
            footprint_name="QFN-16_4x4mm",
            layer="TopLayer",
            x_mm=5.0,
            y_mm=7.0,
        ),
        Component(
            component_id="comp_u2",
            refdes="U2",
            value="LDO_IC",
            footprint="SOIC-8",
            footprint_name="SOIC-8",
            layer="TopLayer",
            x_mm=15.0,
            y_mm=7.0,
        ),
    ]
    return BoardGeometry(
        name="TransientTestBoard",
        outline=outline,
        stackup=stackup,
        nets=nets,
        pads=pads,
        traces=traces,
        polygons=copper,
        components=components,
    )


def test_thermal_schemas_transient_validation_and_caps() -> None:
    """ThermalSolveOptions validates transient mode, caps n_steps/max_snapshots, and forbids extras."""
    opts = ThermalSolveOptions.model_validate(
        {
            "mode": "transient",
            "transient": {
                "duration_s": 5.0,
                "n_steps": 40,
                "initial_state": "steady_preheat",
                "max_snapshots": 10,
                "waveform": {"type": "cooldown", "t_off_s": 0.0},
            },
            "devices": [
                {
                    "refdes": "U1",
                    "dissipation_w": 1.0,
                    "waveform": {"type": "pulse", "t_start_s": 0.0, "pulse_width_s": 0.05},
                    "junction_capacitance_j_per_k": 0.05,
                }
            ],
        }
    )
    assert opts.mode == "transient"
    assert opts.transient is not None
    assert opts.transient.n_steps == 40

    # Cap enforcement: n_steps > 500 and max_snapshots > 24 rejected.
    with pytest.raises(ValidationError):
        ThermalSolveOptions.model_validate({"mode": "transient", "transient": {"n_steps": 501}})
    with pytest.raises(ValidationError):
        ThermalSolveOptions.model_validate({"mode": "transient", "transient": {"max_snapshots": 25}})
    with pytest.raises(ValidationError):
        ThermalSolveOptions.model_validate({"mode": "transient", "transient": {"unknown_field": 1}})


def test_thermal_trial_transient_preheat_cooldown_and_joule() -> None:
    """thermal_trial supports ambient, steady_preheat+cooldown, per-device waveforms, and Joule."""
    clear_thermal_study_cache()
    board = _make_transient_test_board()
    grid = BoardDiscretization(board, 1.0)

    # 1. Steady preheat followed by cooldown
    res_cool = thermal_trial(
        board,
        {
            "mode": "transient",
            "dx_mm": 1.0,
            "ambient_temp_c": 25.0,
            "transient": {
                "duration_s": 20.0,
                "n_steps": 12,
                "time_grid_mode": "piecewise_uniform",
                "initial_state": "steady_preheat",
                "max_snapshots": 4,
                "waveform": {"type": "cooldown", "t_off_s": 0.0},
            },
            "devices": [
                {
                    "refdes": "U1",
                    "dissipation_w": 1.0,
                    "use_package_model": True,
                    "theta_jb_c_per_w": 15.0,
                    "theta_jc_c_per_w": 10.0,
                    "tj_max_c": 125.0,
                }
            ],
        },
        lambda dx: grid,
    )
    assert res_cool["mode"] == "transient"
    tr = res_cool["transient"]
    assert tr["all_steps_converged"] is True
    assert tr["all_steps_balanced"] is True
    assert tr["peak_temp_c"][0] > 26.0
    assert tr["peak_temp_c"][-1] < tr["peak_temp_c"][0]
    assert len(tr["snapshots"]) <= 4
    assert tr["snapshot_scale_max_c"] >= tr["snapshot_scale_min_c"]

    # 2. Per-device independent waveforms + Joule rail scaling
    res_pulse = thermal_trial(
        board,
        {
            "mode": "transient",
            "dx_mm": 1.0,
            "ambient_temp_c": 25.0,
            "transient": {
                "duration_s": 2.0,
                "n_steps": 16,
                "initial_state": "ambient",
                "max_snapshots": 4,
                "joule_waveform": {"type": "pulse", "t_start_s": 0.0, "pulse_width_s": 0.2},
            },
            "devices": [
                {
                    "refdes": "U1",
                    "dissipation_w": 1.2,
                    "use_package_model": True,
                    "theta_jb_c_per_w": 12.0,
                    "theta_jc_c_per_w": 8.0,
                    "tj_max_c": 125.0,
                    "waveform": {"type": "pulse", "t_start_s": 0.0, "pulse_width_s": 0.2},
                },
                {
                    "refdes": "U2",
                    "dissipation_w": 0.6,
                    "use_package_model": True,
                    "theta_jb_c_per_w": 18.0,
                    "theta_jc_c_per_w": 12.0,
                    "tj_max_c": 125.0,
                    "waveform": {"type": "constant", "scale": 1.0},
                },
            ],
        },
        lambda dx: grid,
        dc={
            "net": "VDD",
            "source_refs": ["U1"],
            "sink_refs": ["U2"],
            "v_source": 5.0,
            "total_current_a": 2.0,
        },
    )
    assert res_pulse["mode"] == "transient"
    assert res_pulse["joule_power_w"] > 0.0
    assert res_pulse["transient"]["all_steps_balanced"] is True
    assert "U1" in res_pulse["transient"]["device_junction_temps_c"]
    assert "U2" in res_pulse["transient"]["device_junction_temps_c"]


def test_cli_thermal_solve_transient_option_parsing() -> None:
    """CLI _thermal_cli_options parses transient flags (--transient, --duration-s, --waveform, etc.)."""
    from eprjphys.cli.physics import _thermal_cli_options, register_power

    root = argparse.ArgumentParser()
    sub = root.add_subparsers(dest="command")
    register_power(sub, action_filter="thermal-solve")

    args = root.parse_args(
        [
            "thermal-solve",
            "dummy.eprj",
            "--transient",
            "--duration-s",
            "5.0",
            "--n-steps",
            "20",
            "--initial-state",
            "steady_preheat",
            "--snapshots",
            "6",
            "--device-powers",
            "U1=1.5,U2=0.5",
            "--waveform",
            "cooldown",
            "--waveform",
            "U1=pulse:0,0.05,2.0,0.0",
        ]
    )
    opts = _thermal_cli_options(args)
    assert opts["mode"] == "transient"
    assert opts["transient"]["duration_s"] == 5.0
    assert opts["transient"]["n_steps"] == 20
    assert opts["transient"]["initial_state"] == "steady_preheat"
    assert opts["transient"]["max_snapshots"] == 6
    assert opts["transient"]["waveform"] == {"type": "cooldown"}
    by_ref = {d["refdes"]: d for d in opts["devices"]}
    assert by_ref["U1"]["waveform"]["type"] == "pulse"
    assert by_ref["U1"]["waveform"]["pulse_width_s"] == 0.05


def test_service_and_mcp_transient_end_to_end(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """run_power_thermal_solve and MCP PowerThermalSolveRequest execute transient solves end-to-end."""
    from eprjphys.mcp.schemas.power import PowerThermalSolveRequest
    from eprjphys.services import power_service

    board = _make_transient_test_board()
    dummy_board_path = tmp_path / "transient_board.eprj"
    dummy_board_path.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(power_service, "_thermal_board", lambda bp, ip=None: (board, None))

    req = PowerThermalSolveRequest.model_validate(
        {
            "board_path": str(dummy_board_path),
            "mode": "transient",
            "dx_mm": 1.0,
            "transient": {
                "duration_s": 2.0,
                "n_steps": 8,
                "initial_state": "ambient",
                "max_snapshots": 3,
            },
            "devices": [
                {
                    "refdes": "U1",
                    "dissipation_w": 0.8,
                    "use_package_model": True,
                    "theta_jb_c_per_w": 15.0,
                    "theta_jc_c_per_w": 10.0,
                    "tj_max_c": 125.0,
                    "waveform": {"type": "duty_cycle", "period_s": 1.0, "duty": 0.5},
                }
            ],
        }
    )
    raw = req.model_dump(
        mode="json",
        exclude_none=True,
        exclude_unset=True,
        exclude={"board_path", "board_ref", "board_token", "intent_path", "include_fields"},
    )
    out_compact = power_service.run_power_thermal_solve(
        dummy_board_path, raw, include_fields=False, surface="mcp"
    )
    assert out_compact["mode"] == "transient"
    assert "fields" not in out_compact
    assert all("fields" not in s for s in out_compact["transient"]["snapshots"])
    assert out_compact["transient"]["all_steps_balanced"] is True

    out_full = power_service.run_power_thermal_solve(
        dummy_board_path, raw, include_fields=True, surface="mcp"
    )
    assert len(out_full["fields"]) >= 1
    assert len(out_full["transient"]["snapshots"]) >= 1
    assert len(out_full["transient"]["snapshots"][0]["fields"]) >= 1

    # Verify JSON-serializable output (matching MCP and CLI output contract)
    encoded = json.dumps(out_compact)
    assert "transient" in encoded


def test_cached_thermal_trial_transient_cache_hit_and_steady_isolation() -> None:
    """cached_thermal_trial caches transient results safely without colliding with steady-state entries."""
    from eprjphys.orchestration.thermal_study import cached_thermal_trial

    board = _make_transient_test_board()
    grid_calls = 0

    def get_grid(dx: float):
        nonlocal grid_calls
        grid_calls += 1
        return BoardDiscretization(board, dx_mm=dx)

    tr_req = {
        "mode": "transient",
        "dx_mm": 1.0,
        "ambient_temp_c": 25.0,
        "transient": {
            "duration_s": 1.0,
            "n_steps": 6,
            "initial_state": "ambient",
            "max_snapshots": 3,
        },
        "devices": [
            {
                "refdes": "U1",
                "dissipation_w": 1.0,
                "use_package_model": True,
                "theta_jb_c_per_w": 15.0,
                "theta_jc_c_per_w": 10.0,
                "tj_max_c": 125.0,
                "waveform": {"type": "step", "t_start_s": 0.1},
            }
        ],
    }

    r1 = cached_thermal_trial(board, tr_req, get_grid, geometry_hash="gh-tr-cache")
    calls_after_first = grid_calls
    r2 = cached_thermal_trial(board, tr_req, get_grid, geometry_hash="gh-tr-cache")
    assert grid_calls == calls_after_first  # cache hit
    assert r1["mode"] == "transient"
    assert r2["mode"] == "transient"
    assert r2["transient"]["times_s"] == r1["transient"]["times_s"]
    assert len(r2["transient"]["snapshots"]) == len(r1["transient"]["snapshots"])
    # Mutating returned clone must not corrupt cached entry
    r2["transient"]["times_s"].append(999.0)
    r3 = cached_thermal_trial(board, tr_req, get_grid, geometry_hash="gh-tr-cache")
    assert r3["transient"]["times_s"][-1] != 999.0


def test_transient_ground_return_retention_across_initial_states() -> None:
    """steady_preheat, ambient, and scalar transient starts all retain supply + ground-return Joule losses."""
    import numpy as np

    from eprjphys.solvers.dc_ir_25d import CachedDCIRModel
    from eprjphys.solvers.loop_ir import build_return_model

    clear_thermal_study_cache()
    board = _make_transient_test_board()
    grid = BoardDiscretization(board, 1.0)
    dc = {
        "net": "VDD",
        "source_refs": ["U1"],
        "sink_refs": ["U2"],
        "v_source": 5.0,
        "total_current_a": 3.0,
        "include_loop_gnd": True,
        "gnd_net": "GND",
    }
    base_devices = [
        {
            "refdes": "U1",
            "dissipation_w": 0.5,
            "use_package_model": True,
            "theta_jb_c_per_w": 15.0,
            "theta_jc_c_per_w": 10.0,
            "tj_max_c": 125.0,
        }
    ]

    # 1. Steady preheat retains combined supply + ground-return Joule map at t = 0
    steady_res = thermal_trial(
        board,
        {"dx_mm": 1.0, "ambient_temp_c": 25.0, "devices": base_devices},
        lambda dx: grid,
        dc=dc,
    )
    assert steady_res["ground_joule_power_w"] > 0.0
    assert steady_res["return_net"] == "GND"

    preheat_tr = thermal_trial(
        board,
        {
            "mode": "transient",
            "dx_mm": 1.0,
            "ambient_temp_c": 25.0,
            "transient": {
                "duration_s": 2.0,
                "n_steps": 6,
                "initial_state": "steady_preheat",
                "max_snapshots": 2,
                "waveform": {"type": "constant", "scale": 1.0},
            },
            "devices": base_devices,
        },
        lambda dx: grid,
        dc=dc,
    )
    assert preheat_tr["ground_joule_power_w"] == pytest.approx(
        steady_res["ground_joule_power_w"], rel=1e-4
    )
    assert preheat_tr["joule_power_w"] == pytest.approx(steady_res["joule_power_w"], rel=1e-4)
    assert preheat_tr["return_net"] == "GND"
    assert preheat_tr["transient"]["total_power_w"][0] == pytest.approx(
        0.5 + steady_res["joule_power_w"], rel=1e-4
    )

    # 2. Ambient and scalar starts retain ground-return Joule power matching build_return_model
    for init_state, t0 in (("ambient", 25.0), ("scalar", 65.0)):
        dc_no_gnd = {k: v for k, v in dc.items() if k not in ("include_loop_gnd", "gnd_net")}
        rail = CachedDCIRModel.from_board(
            board,
            **dc_no_gnd,
            dx_mm=grid.dx_mm,
            dy_mm=grid.dx_mm,
            max_grid_cells=grid.max_grid_cells,
            discretization=grid,
            ignore_disconnected_sinks=True,
        )
        t_grid = np.full(rail.copper_mask.shape, t0, dtype=float)
        supply_ir = rail.solve_with_temperature(temp_c=t_grid)
        path, ground = build_return_model(
            board,
            power=supply_ir,
            **dc_no_gnd,
            gnd_net="GND",
            max_grid_cells=grid.max_grid_cells,
        )
        ground_ir = ground.solve_with_temperature(temp_c=t_grid)

        tr_cfg: dict[str, object] = {
            "duration_s": 1.0,
            "n_steps": 4,
            "initial_state": init_state,
            "max_snapshots": 2,
        }
        if init_state == "scalar":
            tr_cfg["initial_temp_c"] = t0
        res = thermal_trial(
            board,
            {
                "mode": "transient",
                "dx_mm": 1.0,
                "ambient_temp_c": 25.0,
                "transient": tr_cfg,
                "devices": base_devices,
            },
            lambda dx: grid,
            dc=dc,
        )
        assert res["ground_joule_power_w"] > 0.0
        assert res["ground_joule_power_w"] == pytest.approx(ground_ir.joule_power_w, rel=1e-5)
        assert res["joule_power_w"] == pytest.approx(
            float(supply_ir.joule_power_map_w.sum() + ground_ir.joule_power_map_w.sum()),
            rel=1e-5,
        )
        assert res["return_net"] == path.net


def test_transient_cooldown_drops_copper_joule_power_and_accepts_frontend_waveform_keys() -> None:
    """Cooldown preset with frontend waveform keys drops both pad_heat_only and copper Joule power to 0."""
    clear_thermal_study_cache()
    board = _make_transient_test_board()
    grid = BoardDiscretization(board, 1.0)
    dc = {
        "net": "VDD",
        "source_refs": ["U1"],
        "sink_refs": ["U2"],
        "v_source": 5.0,
        "total_current_a": 3.0,
        "include_loop_gnd": True,
        "gnd_net": "GND",
    }
    cooldown_wf = {"kind": "cooldown", "t_off_s": 0.0, "scale": 1.0, "idle_scale": 0.0}
    res = thermal_trial(
        board,
        {
            "mode": "transient",
            "dx_mm": 1.0,
            "ambient_temp_c": 25.0,
            "transient": {
                "duration_s": 10.0,
                "n_steps": 8,
                "initial_state": "steady_preheat",
                "max_snapshots": 2,
                "waveform": cooldown_wf,
                "joule_waveform": cooldown_wf,
            },
            "devices": [
                {
                    "refdes": "U1",
                    "dissipation_w": 1.0,
                    "pad_heat_only": True,
                    "waveform": cooldown_wf,
                }
            ],
        },
        lambda dx: grid,
        dc=dc,
    )
    tr = res["transient"]
    assert tr["total_power_w"][0] > 1.0
    assert all(p == pytest.approx(0.0, abs=1e-12) for p in tr["total_power_w"][1:])
    assert tr["peak_temp_c"][-1] < tr["peak_temp_c"][0]


def test_transient_failed_intermediate_step_marks_devices_unverified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-converged or unbalanced intermediate step marks all devices unverified and adds a note."""
    from eprjphys.solvers.thermal_25d import CachedThermalModel

    clear_thermal_study_cache()
    board = _make_transient_test_board()
    grid = BoardDiscretization(board, 1.0)
    orig_solve_transient = CachedThermalModel.solve_transient

    req = {
        "mode": "transient",
        "dx_mm": 1.0,
        "ambient_temp_c": 25.0,
        "transient": {
            "duration_s": 2.0,
            "n_steps": 6,
            "initial_state": "ambient",
            "max_snapshots": 2,
        },
        "devices": [
            {
                "refdes": "U1",
                "dissipation_w": 1.0,
                "use_package_model": True,
                "theta_jb_c_per_w": 15.0,
                "theta_jc_c_per_w": 10.0,
                "tj_max_c": 125.0,
            }
        ],
    }

    # Case 1: Intermediate step fails boundary convergence while final step converges.
    def _fail_conv(self, *args, **kwargs):
        tr = orig_solve_transient(self, *args, **kwargs)
        tr.boundary_converged[1] = False
        tr.boundary_converged[-1] = True
        tr.final_result.boundary_converged = True
        return tr

    monkeypatch.setattr(CachedThermalModel, "solve_transient", _fail_conv)
    res_conv = thermal_trial(board, req, lambda dx: grid)
    assert res_conv["boundary_converged"] is False
    assert all(
        "热边界或电热反馈未收敛" in row["review_reasons"] for row in res_conv["devices"]
    )
    assert all(row["status"]["verification_status"] == "unverified" for row in res_conv["devices"])

    # Case 2: Intermediate step fails heat balance while final step is balanced.
    def _fail_bal(self, *args, **kwargs):
        tr = orig_solve_transient(self, *args, **kwargs)
        tr.heat_balance_error_w[1] = 1.0
        tr.heat_balance_error_w[-1] = 0.0
        tr.final_result.heat_balance_error_w = 0.0
        return tr

    monkeypatch.setattr(CachedThermalModel, "solve_transient", _fail_bal)
    res_bal = thermal_trial(board, req, lambda dx: grid)
    assert res_bal["heat_balance_ok"] is False
    assert all("热平衡误差过大" in row["review_reasons"] for row in res_bal["devices"])
    assert all(row["status"]["verification_status"] == "unverified" for row in res_bal["devices"])


def test_handle_power_thermal_solve_excludes_response_detail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """handle_power_thermal_solve must exclude response_detail from forwarded solver options."""
    import threading

    from eprjphys.mcp.context import McpRuntimeContext
    from eprjphys.mcp.middleware import ToolCallContext
    from eprjphys.mcp.routers import power as power_router
    from eprjphys.mcp.schemas.power import PowerThermalSolveRequest

    dummy_board_path = tmp_path / "detail_board.eprj"
    dummy_board_path.write_text("{}", encoding="utf-8")

    forwarded_raws: list[dict] = []

    def fake_run_power_thermal_solve(
        board_path: Path,
        data: dict,
        *,
        intent_path: Path | None = None,
        include_fields: bool = False,
        surface: str = "mcp",
    ) -> dict:
        forwarded_raws.append(dict(data))
        return {"board_name": "DetailBoard", "mode": "steady"}

    monkeypatch.setattr(power_router, "run_power_thermal_solve", fake_run_power_thermal_solve)

    runtime = McpRuntimeContext()
    for detail in (None, "compact", "standard", "full"):
        payload: dict = {
            "board_path": str(dummy_board_path),
            "dx_mm": 1.0,
            "ambient_temp_c": 25.0,
        }
        if detail is not None:
            payload["response_detail"] = detail
        req = PowerThermalSolveRequest.model_validate(payload)
        call_ctx = ToolCallContext(
            tool_name="eprjphys_power_thermal_solve",
            correlation_id=f"corr-{detail or 'default'}",
            session_id="sess-detail",
            cancel_event=threading.Event(),
        )
        res = power_router.handle_power_thermal_solve(req, runtime, call_ctx)
        assert res["ok"] is True

    assert len(forwarded_raws) == 4
    for raw in forwarded_raws:
        assert "response_detail" not in raw
        assert raw == {"dx_mm": 1.0, "ambient_temp_c": 25.0}


def test_cached_thermal_trial_ignores_response_detail() -> None:
    """cached_thermal_trial must reuse cached results across omitted, compact, standard, and full response_detail."""
    from eprjphys.orchestration.thermal_study import cached_thermal_trial

    clear_thermal_study_cache()
    board = _make_transient_test_board()
    grid_calls = 0

    def get_grid(dx: float):
        nonlocal grid_calls
        grid_calls += 1
        return BoardDiscretization(board, dx_mm=dx)

    base_req = {
        "dx_mm": 1.0,
        "ambient_temp_c": 25.0,
        "devices": [
            {
                "refdes": "U1",
                "dissipation_w": 1.0,
                "use_package_model": True,
                "theta_jb_c_per_w": 15.0,
                "theta_jc_c_per_w": 10.0,
                "tj_max_c": 125.0,
            }
        ],
    }

    r_default = cached_thermal_trial(board, base_req, get_grid, geometry_hash="gh-detail-cache")
    calls_after_first = grid_calls
    assert calls_after_first >= 1

    r_compact = cached_thermal_trial(
        board,
        {**base_req, "response_detail": "compact"},
        get_grid,
        geometry_hash="gh-detail-cache",
    )
    r_standard = cached_thermal_trial(
        board,
        {**base_req, "response_detail": "standard"},
        get_grid,
        geometry_hash="gh-detail-cache",
    )
    r_full = cached_thermal_trial(
        board,
        {**base_req, "response_detail": "full"},
        get_grid,
        geometry_hash="gh-detail-cache",
    )

    assert grid_calls == calls_after_first
    assert r_compact["peak_temp_c"] == r_default["peak_temp_c"]
    assert r_standard["peak_temp_c"] == r_default["peak_temp_c"]
    assert r_full["peak_temp_c"] == r_default["peak_temp_c"]

    # Changing a real thermal parameter must still miss the cache.
    r_hotter_amb = cached_thermal_trial(
        board,
        {**base_req, "ambient_temp_c": 40.0, "response_detail": "full"},
        get_grid,
        geometry_hash="gh-detail-cache",
    )
    assert grid_calls > calls_after_first
    assert r_hotter_amb["peak_temp_c"] > r_default["peak_temp_c"]


