"""Tests for Yee FDTD waveguide propagation with graded absorbing PML."""

from __future__ import annotations

from eprjphys.solvers.em_3d_fdtd_pml_cpml_waveguide import (
    FdtdPmlWaveguideSpec,
    solve_fdtd_pml_waveguide,
)


def test_fdtd_pml_waveguide_suppresses_reflection() -> None:
    res = solve_fdtd_pml_waveguide(FdtdPmlWaveguideSpec())
    assert res["refl_pml_db"] < -35.0
    assert res["suppression_db"] > 35.0
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
