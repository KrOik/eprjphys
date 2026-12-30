"""Unit tests for coupled IBIS victim eye + SSN PDN decap recovery solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.ibis_pdn_ssn_coupled import (
    IbisPdnSsnSpec,
    solve_ibis_pdn_ssn_coupled,
)


def test_ibis_pdn_ssn_recovery_and_conservation() -> None:
    res = solve_ibis_pdn_ssn_coupled(IbisPdnSsnSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["driver_kcl_err_a"] < 1e-12
    assert res["pdn_inv_err"] < 1e-13
    assert res["ssn_after_mv"] < res["ssn_before_mv"]
    assert res["eye_after_opt_mv"] > res["eye_before_opt_mv"] + 10.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_ibis_pdn_ssn_zero_aggressor_identity() -> None:
    res = solve_ibis_pdn_ssn_coupled(IbisPdnSsnSpec(n_aggressors=0))
    assert res["ssn_before_mv"] == pytest.approx(0.0, abs=1e-12)
    assert res["ssn_after_mv"] == pytest.approx(0.0, abs=1e-12)
    assert res["eye_before_opt_mv"] == pytest.approx(res["eye_isolated_mv"], abs=1e-9)


def test_ibis_pdn_ssn_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_ibis_pdn_ssn_coupled(IbisPdnSsnSpec(n_aggressors=-1))
