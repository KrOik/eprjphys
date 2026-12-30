"""Tests for 2D harmonic-averaged FDM coupled microstrip even/odd solver."""

from __future__ import annotations

from eprjphys.solvers.em_2d_microstrip_coupled_fdm_full import (
    CoupledMicrostripFdmSpec,
    solve_coupled_microstrip_fdm,
)


def test_coupled_microstrip_fdm_gauss_and_duality() -> None:
    res = solve_coupled_microstrip_fdm(CoupledMicrostripFdmSpec())
    assert 0.0 < res["z_odd_ohm"] < res["z_even_ohm"]
    assert res["max_gauss_err"] < 1e-11
    assert res["air_duality_err"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True
