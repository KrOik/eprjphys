"""Tests for 2-port PEEC RLC S-parameter extraction."""

from __future__ import annotations

from eprjphys.solvers.peec_3d_rlc_sparam_extract import (
    Peec2PortSparamSpec,
    solve_peec_rlc_sparam_extract,
)


def test_peec_rlc_sparam_passive_reciprocal_and_dc() -> None:
    res = solve_peec_rlc_sparam_extract(Peec2PortSparamSpec())
    assert res["passive"] is True
    assert res["max_sv"] <= 1.0 + 1e-12
    assert res["max_recip_err"] < 1e-13
    assert res["dc_err"] < 1e-12
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
