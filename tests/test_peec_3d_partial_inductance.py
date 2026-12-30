"""Tests for peec_3d_partial_inductance solver (Wave 158)."""

import pytest

from eprjphys.solvers.peec_3d_partial_inductance import (
    Peec3DLoopSpec,
    solve_peec_3d_partial_inductance,
)


def test_symmetry_spd_and_neumann_quadrature() -> None:
    res = solve_peec_3d_partial_inductance(Peec3DLoopSpec(n_bars=4))
    assert res["confidence_level"] == "verified"
    assert res["sym_err"] < 1e-13
    assert res["spd_ok"] is True
    assert res["neumann_err_rel"] < 1e-8
    assert 0.0 < res["l_loop_nh"] < 2.0 * res["l_self_nh"]


def test_invalid_peec_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_peec_3d_partial_inductance(Peec3DLoopSpec(n_bars=1))
