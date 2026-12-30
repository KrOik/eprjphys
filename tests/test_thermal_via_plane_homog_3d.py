"""Tests for thermal_via_plane_homog_3d unit-cell FVM solver (Wave 174)."""

import pytest

from eprjphys.solvers.thermal_via_plane_homog_3d import (
    UnitCellHomog3DSpec,
    solve_thermal_homog_3d,
)


def test_homogeneous_exactness_and_wiener_bounds() -> None:
    hom = solve_thermal_homog_3d(UnitCellHomog3DSpec(homogeneous_check=True))
    assert hom["confidence_level"] == "verified"
    assert hom["flux_err_rel"] < 1e-11
    assert hom["hom_err"] is not None and hom["hom_err"] < 1e-11

    het = solve_thermal_homog_3d(UnitCellHomog3DSpec(homogeneous_check=False))
    assert het["confidence_level"] == "verified"
    assert het["wiener_bounds_ok"] is True
    assert het["flux_err_rel"] < 1e-11
    assert het["k_xy_eff_w_mk"] > het["k_z_eff_w_mk"]


def test_invalid_homog_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_thermal_homog_3d(UnitCellHomog3DSpec(nx=2))
