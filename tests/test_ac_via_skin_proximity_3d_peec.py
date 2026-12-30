"""Tests for exact Bessel/Kelvin cylindrical copper via internal impedance."""

from __future__ import annotations

from eprjphys.solvers.ac_via_skin_proximity_3d_peec import (
    CylindricalViaBesselSpec,
    solve_via_bessel_internal_impedance,
)


def test_via_bessel_internal_impedance_limits() -> None:
    res = solve_via_bessel_internal_impedance(CylindricalViaBesselSpec())
    assert res["dc_r_err"] < 1e-5
    assert res["dc_l_err"] < 1e-4
    assert res["hf_asym_err"] < 0.02
    assert res["r_ac_over_r_dc"] > 1.0
    assert res["provenance"]["conservation"]["passed"] is True
