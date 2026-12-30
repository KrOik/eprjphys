"""Unit tests for nonlinear IBIS driver + causal lossy channel transient solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.ibis_lossy_channel_transient import (
    IbisLossyChannelSpec,
    solve_ibis_lossy_channel_transient,
)


def test_ibis_lossy_kcl_and_dc_loadline() -> None:
    res = solve_ibis_lossy_channel_transient(IbisLossyChannelSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["driver_kcl_err_a"] < 1e-12
    assert res["dc_loadline_err_v"] < 1e-9
    assert res["v_high_dc_v"] > res["v_low_dc_v"]
    assert res["eye_height_mv"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_ibis_lossy_attenuation_reduces_eye() -> None:
    low_loss = solve_ibis_lossy_channel_transient(
        IbisLossyChannelSpec(alpha_skin_db_per_m_sqrt_ghz=0.0, alpha_diel_db_per_m_ghz=0.0)
    )
    high_loss = solve_ibis_lossy_channel_transient(
        IbisLossyChannelSpec(alpha_skin_db_per_m_sqrt_ghz=35.0, alpha_diel_db_per_m_ghz=60.0)
    )
    assert high_loss["eye_height_mv"] < low_loss["eye_height_mv"]
    assert high_loss["il_nyquist_db"] > low_loss["il_nyquist_db"]


def test_ibis_lossy_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_ibis_lossy_channel_transient(IbisLossyChannelSpec(n_fft=300))
    with pytest.raises(ValueError):
        solve_ibis_lossy_channel_transient(IbisLossyChannelSpec(z0_ohm=0.0))
