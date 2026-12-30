"""Unit tests for 2D sparse eigenvalue waveguide TE/TM cutoff solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.em_2d_waveguide_eigen_fem import (
    WaveguideEigen2DSpec,
    solve_waveguide_eigen_2d,
)


def test_waveguide_eigen_te_modes_exact() -> None:
    res = solve_waveguide_eigen_2d(WaveguideEigen2DSpec(mode_type="TE"))
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_err_pct"] < 0.5
    assert res["orth_err"] < 1e-12
    # Rectangular 10x5 mm air TE10 cutoff = 14.9896 GHz.
    assert res["fc_num_ghz"][0] == pytest.approx(14.9896, rel=0.005)
    assert res["provenance"]["conservation"]["passed"] is True


def test_waveguide_eigen_tm_modes_exact() -> None:
    res = solve_waveguide_eigen_2d(WaveguideEigen2DSpec(mode_type="TM"))
    assert res["max_err_pct"] < 0.5
    assert res["orth_err"] < 1e-12
    # TM11 cutoff = 33.518 GHz.
    assert res["fc_num_ghz"][0] == pytest.approx(33.518, rel=0.005)


def test_waveguide_eigen_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_waveguide_eigen_2d(WaveguideEigen2DSpec(width_a_mm=0.0))
