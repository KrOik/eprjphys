"""Unit tests for 2D multi-strand round-wire bundle complex MQS PEEC solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.skin_proximity_round_bundle_peec import (
    RoundBundleMqsSpec,
    solve_round_bundle_mqs,
)


def test_round_bundle_dc_limit() -> None:
    res = solve_round_bundle_mqs(RoundBundleMqsSpec(freq_khz=0.0))
    assert abs(res["f_r"] - 1.0) < 1e-10
    assert res["power_err_rel"] < 1e-12
    assert res["max_kcl_err"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_round_bundle_power_balance_and_subdivision_benefit() -> None:
    solid = solve_round_bundle_mqs(RoundBundleMqsSpec(n_strands=1, freq_khz=500.0))
    bundle = solve_round_bundle_mqs(RoundBundleMqsSpec(n_strands=7, freq_khz=500.0))
    assert solid["power_err_rel"] < 1e-12 and bundle["power_err_rel"] < 1e-12
    assert bundle["max_kcl_err"] < 1e-12
    assert bundle["r_ac_mohm_m"] < solid["r_ac_mohm_m"]
    assert bundle["provenance"]["conservation"]["passed"] is True


def test_round_bundle_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="n_strands"):
        solve_round_bundle_mqs(RoundBundleMqsSpec(n_strands=0))
    with pytest.raises(ValueError, match="gap_factor"):
        solve_round_bundle_mqs(RoundBundleMqsSpec(gap_factor=1.0))
    with pytest.raises(ValueError, match="Non-negative"):
        solve_round_bundle_mqs(RoundBundleMqsSpec(freq_khz=-1.0))
