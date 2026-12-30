"""Tests for LLC resonant converter FHA gain, ZVS phase & power balance."""

from __future__ import annotations

from eprjphys.solvers.power_llc_resonant_fha_thermal import (
    LlcFhaSpec,
    solve_llc_resonant_fha,
)


def test_llc_resonant_fha_identities() -> None:
    res = solve_llc_resonant_fha(LlcFhaSpec())
    assert res["res_err"] < 1e-14
    assert res["power_err_rel"] < 1e-13
    assert res["zvs_ok"] is True
    assert res["provenance"]["conservation"]["passed"] is True
