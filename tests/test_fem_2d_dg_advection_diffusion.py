"""Unit tests for 1D SIPG-DG P1 elliptic solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.fem_2d_dg_advection_diffusion import (
    SipgDg1DSpec,
    solve_sipg_dg_1d,
)


def test_sipg_dg_linear_patch_and_convergence() -> None:
    pt = solve_sipg_dg_1d(SipgDg1DSpec(n_elems=(3, 6), mode="patch_linear"))
    assert pt["fine_err_inf"] < 1e-12
    assert pt["max_sym_err"] < 1e-13
    assert pt["provenance"]["conservation"]["passed"] is True

    cv = solve_sipg_dg_1d(SipgDg1DSpec(n_elems=(4, 8, 16), mode="sinusoidal"))
    assert cv["conv_order"] > 1.9
    assert cv["max_sym_err"] < 1e-13
    assert cv["provenance"]["conservation"]["passed"] is True


def test_sipg_dg_invalid() -> None:
    with pytest.raises(ValueError, match="penalty_coef"):
        solve_sipg_dg_1d(SipgDg1DSpec(penalty_coef=0.5))
