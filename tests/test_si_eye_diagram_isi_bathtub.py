"""Tests for exact discrete ISI PMF convolution eye solver."""

from __future__ import annotations

from eprjphys.solvers.si_eye_diagram_isi_bathtub import (
    IsiPmfEyeSpec,
    solve_isi_pmf_eye,
)


def test_isi_pmf_eye_normalization_and_bounds() -> None:
    res = solve_isi_pmf_eye(IsiPmfEyeSpec())
    assert res["pmf_sum_err"] < 1e-15
    assert res["support_err"] < 1e-15
    assert res["eye_stat_99_mv"] >= res["eye_pda_mv"]
    assert res["provenance"]["conservation"]["passed"] is True
