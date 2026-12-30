"""Tests for rectangular microstrip patch antenna cavity-model synthesis."""

from __future__ import annotations

from eprjphys.solvers.em_2d_patch_antenna_cavity_loss import (
    PatchAntennaSpec,
    solve_patch_antenna_cavity,
)


def test_patch_antenna_cavity_identities() -> None:
    res = solve_patch_antenna_cavity(PatchAntennaSpec())
    assert res["freq_err_rel"] < 1e-13
    assert res["q_sum_err"] < 1e-14
    assert 0.0 < res["rad_eff_pct"] < 100.0
    assert res["provenance"]["conservation"]["passed"] is True
