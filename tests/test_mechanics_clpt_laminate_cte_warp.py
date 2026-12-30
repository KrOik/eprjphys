"""Tests for CLPT [A, B; B, D] PCB thermal warpage solver."""

from __future__ import annotations

from eprjphys.solvers.mechanics_clpt_laminate_cte_warp import (
    ClptWarpSpec,
    solve_clpt_laminate_warp,
)


def test_clpt_laminate_symmetry_and_asymmetric_bow() -> None:
    res = solve_clpt_laminate_warp(ClptWarpSpec())
    assert res["spd_ok"] is True
    assert res["b_sym_norm"] < 1e-6
    assert res["bow_sym_mm"] < 1e-10
    assert res["bow_asym_mm"] > 0.01
    assert res["provenance"]["conservation"]["passed"] is True
