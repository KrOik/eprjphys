"""Tests for trapezoidal IBIS clock Fourier harmonic EMI spectrum."""

from __future__ import annotations

from eprjphys.solvers.ibis_slew_rate_emi_spectrum import (
    IbisClockEmiSpec,
    solve_ibis_clock_emi_spectrum,
)


def test_ibis_clock_emi_parseval() -> None:
    res = solve_ibis_clock_emi_spectrum(IbisClockEmiSpec())
    assert res["parseval_err_rel"] < 1e-4
    assert res["f_knee_mhz"] > 50.0
    assert res["provenance"]["conservation"]["passed"] is True
