"""Challenger regression tests capturing reproducible defects across Directions 01-04."""

from __future__ import annotations

import math

import numpy as np
import pytest
from shapely.geometry import box

from eprjphys.adapters import load_board
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    Via,
)
from eprjphys.demo import demo_board_path
from eprjphys.server.thermal_playback import playback, time_grid
from eprjphys.solvers.copper_pulse import screen_pulse
from eprjphys.solvers.field_verification import review_thermal_grid
from eprjphys.solvers.foil_ac_2d import (
    Conductor2D,
    board_trace_ac_study,
    solve_2d_eddy_cross_section,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    ThermalLayerSpec,
)


def test_dir01_pwm_crank_nicolson_extreme_duty_cycle_energy_conservation():
    """Valid PWM specs accepted by time_grid() must not fail energy balance under CN+Rannacher.

    Root cause: _pwm_power_scale uses `phase <= on_s + 1e-13 * period_s`, whereas
    solve_transient probes `t_prev + 1e-9 * dt_step`. When `1e-9 * dt_step < 1e-13 * period_s`
    (e.g. period_s=1000.0, duty_cycle=0.99999, dt_s=10.0), the OFF step start probe
    evaluates to 1.0 instead of 0.0, injecting spurious half-step power.
    """
    board = BoardGeometry(
        name="pwm_extreme_duty",
        outline=BoardOutline(((0.0, 0.0), (12.0, 0.0), (12.0, 12.0), (0.0, 12.0))),
        stackup=[StackupLayer("TopLayer", 0, "copper", 35e-6, layer_id=1)],
    )
    grid = BoardDiscretization(board, 3.0, max_grid_cells=1_000)
    heater = HeatSourceSpec("U1", "TopLayer", box(3.0, 3.0, 9.0, 9.0), 2.0)

    def build_model():
        return CachedThermalModel.from_specs(
            layers=[ThermalLayerSpec("TopLayer", 35e-6, 0.5)],
            x_coords_mm=grid.x_coords_mm,
            y_coords_mm=grid.y_coords_mm,
            dx_mm=grid.dx_mm,
            dy_mm=grid.dx_mm,
            heat_sources=[heater],
            ambient_temp_c=25.0,
            top_n_hotspots=0,
        )

    spec = dict(waveform="pwm", period_s=1000.0, duty_cycle=0.99999, cycles=1, dt_s=10.0)
    times = time_grid(spec)
    assert len(times) <= 121

    res = playback(
        {"transient": spec, "time_scheme": "crank_nicolson"},
        build_model,
        grid,
        ("TopLayer",),
        25.0,
        [heater],
        None,
    )
    expected_j = 2.0 * spec["period_s"] * spec["duty_cycle"] * spec["cycles"]
    assert res["energy"]["input_j"][-1] == pytest.approx(expected_j, rel=1e-8)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"rho_cp_cu_j_per_m3k": True},
        {"junction_capacitance_j_per_k": True},
        {"initial_junction_temp_c": True},
    ],
)
def test_dir01_solve_transient_rejects_boolean_as_numeric(kwargs):
    """solve_transient must reject bool arguments instead of treating True as 1.0 SI unit."""
    x = np.arange(4) + 0.5
    heater = HeatSourceSpec(
        "U1", "Top", box(1.0, 1.0, 3.0, 3.0), 1.0, theta_jb_c_per_w=20.0
    )
    model = CachedThermalModel.from_specs(
        layers=[ThermalLayerSpec("Top", 35e-6, 1.0)],
        x_coords_mm=x,
        y_coords_mm=x,
        dx_mm=1.0,
        dy_mm=1.0,
        heat_sources=[heater],
        ambient_temp_c=25.0,
        top_n_hotspots=0,
    )
    with pytest.raises((TypeError, ValueError)):
        model.solve_transient(duration_s=1.0, dt_s=0.5, **kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"dx_mm": True},
        {"ambient_temp_c": True},
        {"relative_tolerance": False},
        {"abs_tol_c": True},
    ],
)
def test_dir02_review_thermal_grid_rejects_boolean_as_numeric(kwargs):
    """review_thermal_grid must reject bool scalars instead of coercing True/False to 1.0/0.0."""
    board = load_board(demo_board_path())
    with pytest.raises((TypeError, ValueError)):
        review_thermal_grid(board, device_powers={"LDO1": 1.0}, **kwargs)


def test_dir03_coupled_diffusion_split_foil_fr4_capacitance_not_inflated():
    """Adjacent layers with split-foil cut cells must not double-count FR-4 column area.

    On a two-layer board with two parallel 0.4 mm strips in the same 1.0 mm grid cell on
    both Top and Bot, total FR-4 thermal capacity in the 0.2 mm core equals C_fr4 ~ 1.57 * C_cu
    once equilibrated. Double-counting overlapping primary/secondary FR-4 columns inflates
    fr4_stored_j / cu_stored_j by ~38% at dx=1.0 mm.
    """
    board = BoardGeometry(
        name="split_two_layer",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 0.2e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"P": NetInfo("P")},
        polygons=[
            CopperPolygon("P", "Top", ((0, 0.0), (10, 0.0), (10, 0.4), (0, 0.4), (0, 0.0))),
            CopperPolygon("P", "Top", ((0, 0.6), (10, 0.6), (10, 1.0), (0, 1.0), (0, 0.6))),
            CopperPolygon("P", "Bot", ((0, 0.0), (10, 0.0), (10, 0.4), (0, 0.4), (0, 0.0))),
            CopperPolygon("P", "Bot", ((0, 0.6), (10, 0.6), (10, 1.0), (0, 1.0), (0, 0.6))),
        ],
        pads=[
            Pad("J", "1", "P", "Top", 0.5, 0.2, 0.4, 0.3),
            Pad("J", "2", "P", "Top", 0.5, 0.8, 0.4, 0.3),
            Pad("U", "1", "P", "Top", 9.5, 0.2, 0.4, 0.3),
            Pad("U", "2", "P", "Top", 9.5, 0.8, 0.4, 0.3),
        ],
        vias=[
            Via("P", 5.0, 0.2, 0.2, 0.3, "Top", "Bot", plating_m=18e-6),
            Via("P", 5.0, 0.8, 0.2, 0.3, "Top", "Bot", plating_m=18e-6),
        ],
    )
    cfg = {
        "model_mode": "coupled_diffusion",
        "waveform": "single_square",
        "duration_ms": 500.0,
        "initial_c": 25.0,
        "rise_limit_k": 100.0,
        "include_convection": False,
        "include_radiation": False,
    }
    coarse = screen_pulse(
        board,
        "P",
        cfg,
        current_a=8.0,
        voltage_v=5.0,
        dx_mm=1.0,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["U"],
    )
    fine = screen_pulse(
        board,
        "P",
        cfg,
        current_a=8.0,
        voltage_v=5.0,
        dx_mm=0.2,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["U"],
    )
    ratio_coarse = coarse["energy_audit"]["fr4_stored_j"] / coarse["energy_audit"]["cu_stored_j"]
    ratio_fine = fine["energy_audit"]["fr4_stored_j"] / fine["energy_audit"]["cu_stored_j"]
    assert math.isclose(ratio_coarse, ratio_fine, rel_tol=0.05)


def test_dir04_port_group_parallel_return_rdc_consistency():
    """Parallel return conductors sharing port_group must yield rac == rdc at f=0 (ratio == 1)."""
    conds = [
        Conductor2D("sig", -0.1, 0.1, 0.0, 0.035, current_rms_a=1.0),
        Conductor2D(
            "ret_sliver",
            0.2,
            0.25,
            0.0,
            0.035,
            role="return",
            current_rms_a=-1.0,
            port_group="ret",
        ),
        Conductor2D(
            "ret_plane",
            -5.0,
            5.0,
            -0.235,
            -0.200,
            role="return",
            current_rms_a=0.0,
            port_group="ret",
        ),
    ]
    res = solve_2d_eddy_cross_section(
        conds,
        frequency_hz=0.0,
        roughness_model="smooth",
        roughness="smooth",
        include_proximity_breakdown=False,
    )
    assert res["rac_ohm_m"] == pytest.approx(res["rdc_ohm_m"], rel=1e-9)
    assert res["ac_to_dc_ratio"] == pytest.approx(1.0, rel=1e-9)


@pytest.mark.parametrize("net", ["PB3", "PA6", "PA8", "PC13"])
def test_dir04_demo_board_trace_ac_to_dc_ratio_not_below_unity(net):
    """Real board nets with parallel coplanar/plane returns must satisfy R_ac(f) >= R_dc."""
    board = load_board(demo_board_path())
    res_dc = board_trace_ac_study(board, net, frequency_hz=0.0, current_rms_a=1.0)
    res_ac = board_trace_ac_study(board, net, frequency_hz=100e6, current_rms_a=1.0)
    assert res_dc["ac_to_dc_ratio"] == pytest.approx(1.0, rel=1e-9)
    assert res_ac["ac_to_dc_ratio"] >= 1.0 - 1e-9
