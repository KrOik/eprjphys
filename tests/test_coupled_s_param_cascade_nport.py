"""Tests for coupled_s_param_cascade_nport Redheffer solver (Wave 169)."""

import pytest

from eprjphys.solvers.coupled_s_param_cascade_nport import (
    RedhefferChannelSpec,
    solve_redheffer_cascade,
)


def test_lossless_unitarity_and_zero_parasitic_identity() -> None:
    res = solve_redheffer_cascade(
        RedhefferChannelSpec(alpha_db_per_m_at_1ghz=0.0, c_via_pf=0.0, l_pkg_nh=0.0)
    )
    assert res["confidence_level"] == "verified"
    assert res["max_unitarity_err"] < 1e-12
    assert res["zero_par_err"] < 1e-12
    assert res["max_recip"] < 1e-12


def test_lossy_channel_with_parasitics_passive() -> None:
    res = solve_redheffer_cascade(RedhefferChannelSpec())
    assert res["confidence_level"] == "verified"
    assert res["max_sv"] <= 1.0 + 1e-12
    assert res["max_recip"] < 1e-12
    assert res["il_fmax_db"] > 0.5


def test_invalid_redheffer_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_redheffer_cascade(RedhefferChannelSpec(z0_ohm=0.0))
