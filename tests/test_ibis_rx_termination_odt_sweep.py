"""Tests for high-speed Rx ODT termination reflection & ratio symmetry."""

from __future__ import annotations

from eprjphys.solvers.ibis_rx_termination_odt_sweep import (
    OdtSweepSpec,
    solve_odt_termination_sweep,
)


def test_odt_termination_sweep_symmetry_and_zero() -> None:
    res = solve_odt_termination_sweep(OdtSweepSpec())
    assert res["gamma_matched"] == 0.0
    assert res["sym_err"] < 1e-15
    assert res["passive"] is True
    assert res["provenance"]["conservation"]["passed"] is True
