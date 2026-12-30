"""Unit tests for 3D Q1 hexahedral linear elasticity & thermostress FEM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pcb_q1_hex_thermostress_3d import (
    Q1HexThermoStressSpec,
    solve_pcb_q1_hex_thermostress_3d,
)


def test_q1_hex_free_expansion_zero_stress_identity() -> None:
    res = solve_pcb_q1_hex_thermostress_3d(
        Q1HexThermoStressSpec(mode="free_expansion", nx=3, ny=2, nz=2)
    )
    assert res["rb_err_rel"] < 1e-12
    assert res["max_von_mises_mpa"] < 1e-9
    assert res["max_disp_um"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_q1_hex_constrained_1d_exact_analytical_stress() -> None:
    res = solve_pcb_q1_hex_thermostress_3d(
        Q1HexThermoStressSpec(mode="constrained_1d", nx=4, ny=2, nz=2, nu_fr4=0.0)
    )
    assert res["rb_err_rel"] < 1e-12
    assert res["ana_err_rel"] is not None and res["ana_err_rel"] < 1e-10
    assert res["mean_sigma_xx_mpa"] < 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_q1_hex_bimaterial_cu_fr4_stress_and_scaling() -> None:
    base = solve_pcb_q1_hex_thermostress_3d(Q1HexThermoStressSpec(delta_t_k=100.0))
    dbl = solve_pcb_q1_hex_thermostress_3d(Q1HexThermoStressSpec(delta_t_k=200.0))
    assert base["rb_err_rel"] < 1e-12
    assert base["max_von_mises_mpa"] > 0.0
    assert abs(dbl["max_von_mises_mpa"] / base["max_von_mises_mpa"] - 2.0) < 1e-9
    assert base["provenance"]["conservation"]["passed"] is True


def test_q1_hex_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_pcb_q1_hex_thermostress_3d(Q1HexThermoStressSpec(lx_mm=0.0))
    with pytest.raises(ValueError, match="Unsupported mode"):
        solve_pcb_q1_hex_thermostress_3d(Q1HexThermoStressSpec(mode="unknown"))
    with pytest.raises(ValueError, match="cu_top_layers"):
        solve_pcb_q1_hex_thermostress_3d(Q1HexThermoStressSpec(cu_top_layers=4, nz=4))
