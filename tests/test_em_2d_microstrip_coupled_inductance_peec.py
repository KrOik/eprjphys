"""Tests for 2D coupled microstrip image Green's function inductance matrix."""

from __future__ import annotations

from eprjphys.solvers.em_2d_microstrip_coupled_inductance_peec import (
    CoupledMicrostripLSpec,
    solve_coupled_microstrip_inductance,
)


def test_coupled_microstrip_inductance_spd_and_sym() -> None:
    res = solve_coupled_microstrip_inductance(CoupledMicrostripLSpec())
    assert res["sym_err"] == 0.0
    assert res["spd_ok"] is True
    assert res["coupling_far_k"] < res["coupling_k"]
    assert res["provenance"]["conservation"]["passed"] is True
