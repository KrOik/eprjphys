"""Tests for complementary differential IBIS driver pair skew simulation."""

from __future__ import annotations

from eprjphys.solvers.ibis_diff_pair_skew_eye_sim import (
    IbisDiffSkewSpec,
    solve_ibis_diff_skew,
)


def test_ibis_diff_skew_kcl_and_common_mode() -> None:
    res = solve_ibis_diff_skew(IbisDiffSkewSpec())
    assert res["max_kcl_err_a"] < 1e-13
    assert res["cm_spike_zero_skew_mv"] < 1e-11
    assert res["cm_spike_skewed_mv"] > 10.0
    assert res["provenance"]["conservation"]["passed"] is True
