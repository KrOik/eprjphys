"""Unit tests for nonlinear ferrite B(H) saturation & energy/co-energy identity."""

from __future__ import annotations

import pytest

from eprjphys.solvers.nonlinear_ferrite_bh_saturation import (
    FerriteBhSatSpec,
    solve_nonlinear_ferrite_bh,
)


def test_ferrite_bh_legendre_and_rolloff() -> None:
    res = solve_nonlinear_ferrite_bh(FerriteBhSatSpec())
    assert res["legendre_err_rel"] < 1e-12
    assert res["l_bias_uh"] < res["l_zero_uh"]
    assert res["rolloff_pct"] > 5.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_ferrite_bh_invalid() -> None:
    with pytest.raises(ValueError, match="Positive"):
        solve_nonlinear_ferrite_bh(FerriteBhSatSpec(b_sat_t=0.0))
