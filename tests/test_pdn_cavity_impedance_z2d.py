"""Unit tests for 2D lossy PDN cavity transfer impedance Z_ij(f) solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pdn_cavity_impedance_z2d import (
    PdnCavityZ2DSpec,
    solve_pdn_cavity_z2d,
)


def test_pdn_cavity_z2d_reciprocity_passivity_and_cap_limit() -> None:
    res = solve_pdn_cavity_z2d(PdnCavityZ2DSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["passive"] is True
    assert res["recip_err"] < 1e-14
    assert res["lf_cap_err_rel"] < 5e-2
    assert res["z11_peak_ohm"] > 0.1
    assert res["provenance"]["conservation"]["passed"] is True


def test_pdn_cavity_z2d_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_pdn_cavity_z2d(PdnCavityZ2DSpec(dielectric_h_mm=0.0))
    with pytest.raises(ValueError):
        solve_pdn_cavity_z2d(PdnCavityZ2DSpec(f_min_mhz=500.0, f_max_mhz=100.0))
