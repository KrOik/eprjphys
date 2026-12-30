"""Tests for pdn_cavity_eigen_2d Helmholtz eigenvalue solver (Wave 152)."""

import pytest

from eprjphys.solvers.pdn_cavity_eigen_2d import (
    PdnCavityEigenSpec,
    solve_pdn_cavity_eigenmodes,
)


def test_clean_rectangle_matches_analytical_and_converges() -> None:
    res = solve_pdn_cavity_eigenmodes(
        PdnCavityEigenSpec(nx=40, ny=24, n_modes=5, check_convergence=True)
    )
    assert res["confidence_level"] == "verified"
    assert res["max_rel_err_pct"] < 1.0
    assert res["convergence"] is not None


def test_stitching_vias_raise_fundamental_mode() -> None:
    bare = solve_pdn_cavity_eigenmodes(PdnCavityEigenSpec(nx=24, ny=16))
    stitched = solve_pdn_cavity_eigenmodes(
        PdnCavityEigenSpec(
            nx=24,
            ny=16,
            via_coords_mm=((20.0, 30.0), (50.0, 30.0), (80.0, 30.0)),
        )
    )
    assert stitched["f1_mhz"] > bare["f1_mhz"]


def test_invalid_cavity_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_pdn_cavity_eigenmodes(PdnCavityEigenSpec(er=0.5))
