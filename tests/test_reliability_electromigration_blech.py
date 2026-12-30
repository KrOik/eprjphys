"""Tests for Korhonen/Blech electromigration stress-gradient screening."""

from __future__ import annotations

from eprjphys.solvers.reliability_electromigration_blech import (
    BlechEmSpec,
    solve_blech_electromigration,
)


def test_blech_electromigration_identity() -> None:
    res = solve_blech_electromigration(BlechEmSpec())
    assert res["identity_err"] < 1e-14
    assert res["jl_crit_a_cm"] > 0.0
    assert res["confidence_level"] == "screen_only"
    assert res["provenance"]["conservation"]["passed"] is True
