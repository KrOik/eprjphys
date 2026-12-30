"""Tests for 2D P1 FEM TM waveguide cutoff mode solver."""

from __future__ import annotations

from eprjphys.solvers.em_2d_waveguide_fem_tm_modes import (
    TmWaveguideFemSpec,
    solve_waveguide_fem_tm_modes,
)


def test_waveguide_fem_tm_modes_accuracy_and_orthogonality() -> None:
    res = solve_waveguide_fem_tm_modes(TmWaveguideFemSpec())
    assert res["max_err_pct"] < 1.5
    assert res["orth_err"] < 1e-13
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
