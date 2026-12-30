"""Tests for causal Djordjevic-Sarkar broadband permittivity dispersion model."""

from __future__ import annotations

from eprjphys.solvers.em_2d_dielectric_loss_tangent_disp import (
    DjordjevicSarkarSpec,
    solve_djordjevic_sarkar_dispersion,
)


def test_djordjevic_sarkar_causal_and_monotone() -> None:
    res = solve_djordjevic_sarkar_dispersion(DjordjevicSarkarSpec())
    assert res["dc_err"] < 1e-13
    assert res["eps_ref_fit_err"] < 1e-12
    assert res["passive_loss"] is True
    assert res["monotone_alpha"] is True
    assert res["provenance"]["conservation"]["passed"] is True
