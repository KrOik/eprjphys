"""Tests for 2D FVM symmetric stripline Laplace solver."""

from __future__ import annotations

from eprjphys.solvers.em_2d_shielded_stripline_fvm import (
    ShieldedStriplineFvmSpec,
    solve_shielded_stripline_fvm,
)


def test_shielded_stripline_fvm_gauss_and_analytical() -> None:
    res = solve_shielded_stripline_fvm(ShieldedStriplineFvmSpec())
    assert res["gauss_err"] < 1e-12
    assert res["rel_err"] < 0.08
    assert res["provenance"]["conservation"]["passed"] is True
