"""Unit tests for 2D Yee-grid Maxwell TMz FDTD solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.fdtd_2d_te_tm_pml import Fdtd2DTmzSpec, solve_fdtd_2d_tmz


def test_fdtd_2d_tmz_pec_cavity_energy_and_tm11() -> None:
    res = solve_fdtd_2d_tmz(Fdtd2DTmzSpec(boundary="pec"))
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_energy_drift"] < 1e-11
    assert res["f11_err_pct"] is not None and res["f11_err_pct"] < 1.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_fdtd_2d_tmz_mur_abc_absorption() -> None:
    res = solve_fdtd_2d_tmz(Fdtd2DTmzSpec(boundary="mur", n_steps=280))
    assert res["energy_retained_ratio"] < 0.05
    assert res["provenance"]["conservation"]["passed"] is True


def test_fdtd_2d_tmz_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="Grid"):
        solve_fdtd_2d_tmz(Fdtd2DTmzSpec(nx=4))
    with pytest.raises(ValueError, match="Unsupported boundary"):
        solve_fdtd_2d_tmz(Fdtd2DTmzSpec(boundary="invalid"))
    with pytest.raises(ValueError, match="cfl_factor"):
        solve_fdtd_2d_tmz(Fdtd2DTmzSpec(cfl_factor=1.05))
