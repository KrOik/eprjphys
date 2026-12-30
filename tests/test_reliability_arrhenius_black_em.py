"""Tests for Arrhenius thermal acceleration & Black EM lifetime ratio."""

from __future__ import annotations

from eprjphys.solvers.reliability_arrhenius_black_em import (
    ArrheniusBlackSpec,
    solve_arrhenius_black_af,
)


def test_arrhenius_black_af_group_identities() -> None:
    res = solve_arrhenius_black_af(ArrheniusBlackSpec())
    assert res["refl_err"] == 0.0
    assert res["mult_err_rel"] < 1e-14
    assert res["confidence_level"] == "screen_only"
    assert res["provenance"]["conservation"]["passed"] is True
