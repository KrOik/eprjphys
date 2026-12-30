"""Tests for BGA package & PCB differential warpage coplanarity screening."""

from __future__ import annotations

from eprjphys.solvers.mechanics_bga_warpage_coplanarity import (
    BgaCoplanaritySpec,
    solve_bga_warpage_coplanarity,
)


def test_bga_warpage_coplanarity_sagitta() -> None:
    res = solve_bga_warpage_coplanarity(BgaCoplanaritySpec())
    assert res["matched_gap_mm"] == 0.0
    assert res["w_gap_mm"] > 0.0
    assert res["confidence_level"] == "screen_only"
    assert res["provenance"]["conservation"]["passed"] is True
