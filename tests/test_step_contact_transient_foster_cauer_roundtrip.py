"""Tests for 1D transient FVM -> Foster -> Lanczos Cauer -> SPICE round-trip."""

from __future__ import annotations

from eprjphys.solvers.step_contact_transient_foster_cauer_roundtrip import (
    StepRcRoundtripSpec,
    solve_transient_foster_cauer_roundtrip,
)


def test_transient_foster_cauer_roundtrip_verified() -> None:
    res = solve_transient_foster_cauer_roundtrip(StepRcRoundtripSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["energy_err_rel"] < 1e-12
    assert res["rel_rmse"] < 0.05
    assert res["dc_err"] < 1e-9
    assert res["freq_err"] < 1e-8
    assert res["provenance"]["conservation"]["passed"] is True
