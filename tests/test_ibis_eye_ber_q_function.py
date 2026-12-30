"""Tests for exact Gaussian Q-function BER-to-SNR table & inverse verifier."""

from __future__ import annotations

from eprjphys.solvers.ibis_eye_ber_q_function import BerQTableSpec, solve_ber_q_table


def test_ber_q_table_inversion_and_monotonicity() -> None:
    res = solve_ber_q_table(BerQTableSpec())
    assert res["max_rt_err_rel"] < 1e-11
    assert res["monotone"] is True
    assert res["provenance"]["conservation"]["passed"] is True
