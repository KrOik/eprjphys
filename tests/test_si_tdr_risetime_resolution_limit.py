"""Tests for TDR spatial discontinuity resolution & reflection solver."""

from __future__ import annotations

from eprjphys.solvers.si_tdr_risetime_resolution_limit import (
    TdrResolutionSpec,
    solve_tdr_risetime_resolution,
)


def test_tdr_risetime_resolution_identities() -> None:
    res = solve_tdr_risetime_resolution(TdrResolutionSpec())
    assert res["rt_err_ps"] < 1e-12
    assert res["gamma_matched"] == 0.0
    assert res["d_min_mm"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
