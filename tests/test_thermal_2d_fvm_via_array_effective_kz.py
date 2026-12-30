"""Tests for 2D FVM unit-cell plated-via effective k_z homogenization."""

from __future__ import annotations

from eprjphys.solvers.thermal_2d_fvm_via_array_effective_kz import (
    ViaUnitCellKzSpec,
    solve_via_unit_cell_kz,
)


def test_via_unit_cell_kz_wiener_bounds_and_flux() -> None:
    res = solve_via_unit_cell_kz(ViaUnitCellKzSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["flux_err_rel"] < 1e-12
    assert res["bounds_ok"] is True
    assert res["provenance"]["conservation"]["passed"] is True
