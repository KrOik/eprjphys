"""Tests for thermal_3d_axi_transient axisymmetric FVM solver (Wave 154)."""

import pytest

from eprjphys.solvers.thermal_3d_axi_transient import (
    AxiThermal3DSpec,
    solve_thermal_3d_axi_transient,
)


def test_energy_balance_and_via_monotonicity() -> None:
    no_via = solve_thermal_3d_axi_transient(AxiThermal3DSpec(has_thermal_via=False))
    with_via = solve_thermal_3d_axi_transient(AxiThermal3DSpec(has_thermal_via=True))
    assert no_via["confidence_level"] == "verified"
    assert with_via["confidence_level"] == "verified"
    assert no_via["energy_balance_rel"] < 1e-11
    assert with_via["energy_balance_rel"] < 1e-11
    assert with_via["z_th_steady_k_w"] < no_via["z_th_steady_k_w"]


def test_uniform_1d_slab_steady_limit() -> None:
    # Die covers entire board radius with identical top/bottom cooling -> exact 1D resistance.
    res = solve_thermal_3d_axi_transient(
        AxiThermal3DSpec(
            die_radius_mm=20.0,
            board_radius_mm=20.0,
            h_top_w_m2k=20.0,
            h_bot_w_m2k=20.0,
            has_thermal_via=False,
        )
    )
    assert res["energy_balance_rel"] < 1e-11
    # Exact 1D resistance of slab with top flux q and symmetric cooling h:
    # u_top = q * (1 + h*R_z) / (h * (2 + h*R_z)) -> for thin PCB (h*R_z << 1), R_tot ~= 1/(2*h*A).
    import math

    area = math.pi * (0.020**2)
    z_approx = 1.0 / (2.0 * 20.0 * area)
    assert abs(res["z_th_steady_k_w"] - z_approx) / z_approx < 0.05


def test_invalid_axi_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_thermal_3d_axi_transient(AxiThermal3DSpec(die_radius_mm=25.0, board_radius_mm=20.0))
