"""Tests for buck converter CCM/DCM critical inductance boundary & gain."""

from __future__ import annotations

from eprjphys.solvers.power_buck_dcm_boundary_crit import (
    BuckDcmBoundarySpec,
    solve_buck_dcm_boundary,
)


def test_buck_dcm_boundary_identities() -> None:
    res = solve_buck_dcm_boundary(BuckDcmBoundarySpec())
    assert res["i_min_err"] < 1e-14
    assert res["cont_err"] < 1e-14
    assert res["power_err_rel"] < 1e-14
    assert res["provenance"]["conservation"]["passed"] is True
