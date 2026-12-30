"""Tests for 3D overlapping alternating Schwarz DDM thermal solver."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_aniso_schwarz_ddm import (
    Schwarz3DThermalSpec,
    solve_schwarz_3d_thermal_ddm,
)


def test_schwarz_3d_thermal_ddm_matches_monolithic() -> None:
    res = solve_schwarz_3d_thermal_ddm(Schwarz3DThermalSpec())
    assert res["ddm_err_rel"] < 1e-10
    assert res["energy_err_rel"] < 1e-10
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
