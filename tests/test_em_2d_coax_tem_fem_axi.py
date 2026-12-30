"""Tests for axisymmetric coaxial electrostatic FEM solver."""

from __future__ import annotations

from eprjphys.solvers.em_2d_coax_tem_fem_axi import (
    CoaxAxiFemSpec,
    solve_coax_axi_fem,
)


def test_coax_axi_fem_matches_analytical_and_conserves_charge() -> None:
    res = solve_coax_axi_fem(CoaxAxiFemSpec())
    assert res["cap_err_rel"] < 0.002
    assert res["v_max_err_rel"] < 0.005
    assert res["charge_bal_err"] < 1e-12
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
