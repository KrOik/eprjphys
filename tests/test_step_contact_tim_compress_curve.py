"""Tests for nonlinear elastomeric TIM compression BLT(P) curve."""

from __future__ import annotations

from eprjphys.solvers.step_contact_tim_compress_curve import (
    TimCompressSpec,
    solve_tim_compression_curve,
)


def test_tim_compression_monotonic_and_additive() -> None:
    res = solve_tim_compression_curve(TimCompressSpec())
    assert res["monotone"] is True
    assert res["add_err"] < 1e-14
    assert res["r_th_600kpa_k_w"] < res["r_th_200kpa_k_w"] < res["r_th_50kpa_k_w"]
    assert res["provenance"]["conservation"]["passed"] is True
