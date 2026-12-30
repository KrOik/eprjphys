"""Tests for 4-port unitary balun mixed-mode S-parameter verifier."""

from __future__ import annotations

from eprjphys.solvers.si_s_param_mixed_mode_balun import (
    BalunMixedModeSpec,
    solve_balun_mixed_mode,
)


def test_balun_mixed_mode_unitary_reciprocal_and_cmrr() -> None:
    res = solve_balun_mixed_mode(BalunMixedModeSpec())
    assert res["unitarity_err"] < 1e-14
    assert res["recip_err"] < 1e-14
    assert res["ideal_scd"] < 1e-14
    assert res["cmrr_db"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
