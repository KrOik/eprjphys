"""Analytical vs 2D FVM DC IR-Drop, neckdown, island detection, and electro-thermal tests."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.solvers.analytical import (
    copper_resistivity,
    ipc2152_approx_current_a,
    trace_ir_drop_and_power,
    via_barrel_resistance_ohm,
)
from eprjphys.solvers.dc_ir import solve_dc_ir_grid
from eprjphys.solvers.electro_thermal import solve_coupled_electro_thermal


def test_fvm_matches_analytical_1oz_straight_trace() -> None:
    nx, ny = 51, 5
    length_m = mm_to_m(50.0)
    width_m = mm_to_m(2.0)
    thickness_m = oz_to_m(1.0)
    current_a = 3.0

    dx_m = length_m / (nx - 1)
    dy_m = width_m / ny

    copper = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    exact = trace_ir_drop_and_power(length_m, width_m, thickness_m, current_a, temp_c=25.0)
    fvm = solve_dc_ir_grid(copper, dx_m, dy_m, thickness_m, src, snk, current_a, temp_c=25.0)

    assert math.isclose(fvm.sink_avg_ir_drop_v, exact.voltage_drop_v, rel_tol=1e-6)
    assert math.isclose(fvm.effective_resistance_ohm, exact.resistance_ohm, rel_tol=1e-6)
    assert math.isclose(fvm.joule_power_w, exact.joule_power_w, rel_tol=1e-6)
    assert math.isclose(
        fvm.peak_current_density_a_per_mm2,
        exact.current_density_a_per_mm2,
        rel_tol=1e-4,
    )
    assert fvm.island_cell_count == 0


def test_copper_neckdown_and_floating_island_detection() -> None:
    ny, nx = 9, 21
    dx_m = dy_m = mm_to_m(0.5)
    thickness_m = oz_to_m(1.0)

    uniform = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(uniform)
    snk = np.zeros_like(uniform)
    src[:, 0] = True
    snk[:, -1] = True

    # Carve antipad-like cutout in the middle to create local neckdown + a detached copper island.
    notched = uniform.copy()
    notched[0:6, 9:12] = False  # leaves only rows 6..8 (3 cells wide) as neckdown
    notched[1:4, 10] = True  # isolated copper island inside the cutout (3 cells)

    res_uniform = solve_dc_ir_grid(uniform, dx_m, dy_m, thickness_m, src, snk, current_a=2.0)
    res_notched = solve_dc_ir_grid(notched, dx_m, dy_m, thickness_m, src, snk, current_a=2.0)

    assert res_notched.island_cell_count == 3
    assert res_notched.effective_resistance_ohm > res_uniform.effective_resistance_ohm
    assert (
        res_notched.peak_current_density_a_per_mm2
        > res_uniform.peak_current_density_a_per_mm2 * 1.8
    )


def test_coupled_electro_thermal_temperature_drift() -> None:
    nx, ny = 41, 4
    dx_m = mm_to_m(40.0) / (nx - 1)
    dy_m = mm_to_m(1.5) / ny
    thickness_m = oz_to_m(1.0)

    copper = np.ones((ny, nx), dtype=bool)
    src = np.zeros_like(copper)
    snk = np.zeros_like(copper)
    src[:, 0] = True
    snk[:, -1] = True

    cold = solve_dc_ir_grid(copper, dx_m, dy_m, thickness_m, src, snk, current_a=4.0, temp_c=25.0)
    coupled = solve_coupled_electro_thermal(
        copper,
        dx_m,
        dy_m,
        thickness_m,
        src,
        snk,
        current_a=4.0,
        r_theta_c_per_w=35.0,
        device_power_w=0.5,
        ambient_temp_c=25.0,
    )

    assert coupled.converged is True
    assert coupled.thermal_runaway_risk is False
    assert coupled.steady_temp_c > 40.0
    assert coupled.final_ir_result.sink_avg_ir_drop_v > cold.sink_avg_ir_drop_v


def test_analytical_helpers_sanity() -> None:
    assert copper_resistivity(85.0) > copper_resistivity(25.0)
    r_via = via_barrel_resistance_ohm(
        drill_diam_m=mm_to_m(0.3),
        plating_thickness_m=20.0e-6,
        barrel_length_m=mm_to_m(1.6),
    )
    assert 0.5e-3 < r_via < 5.0e-3
    assert ipc2152_approx_current_a(cross_section_mil2=40.0, delta_t_c=10.0) > 1.5

    with pytest.raises(ValueError):
        via_barrel_resistance_ohm(0.0, 20e-6, 1.6e-3)
