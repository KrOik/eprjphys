"""Unit tests for nonlinear 2D transient phase-change enthalpy FVM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_2d_phase_change_pcm import (
    PcmEnthalpy2DSpec,
    solve_thermal_2d_phase_change_pcm,
)


def test_pcm_enthalpy_conservation_and_buffering() -> None:
    pcm = solve_thermal_2d_phase_change_pcm(PcmEnthalpy2DSpec())
    sensible = solve_thermal_2d_phase_change_pcm(PcmEnthalpy2DSpec(latent_j_m3=0.0))
    assert pcm["enthalpy_err_rel"] < 1e-10
    assert sensible["enthalpy_err_rel"] < 1e-10
    assert pcm["t_max_c"] < sensible["t_max_c"]
    assert pcm["melt_fraction_mean"] > 0.0
    assert pcm["provenance"]["conservation"]["passed"] is True


def test_pcm_zero_power_identity_and_invalid() -> None:
    zero = solve_thermal_2d_phase_change_pcm(PcmEnthalpy2DSpec(power_w=0.0))
    assert zero["enthalpy_err_rel"] == 0.0
    assert abs(zero["t_max_c"] - 35.0) < 1e-12
    with pytest.raises(ValueError, match="Grid"):
        solve_thermal_2d_phase_change_pcm(PcmEnthalpy2DSpec(nx=2))
    with pytest.raises(ValueError, match="positive"):
        solve_thermal_2d_phase_change_pcm(PcmEnthalpy2DSpec(dt_mushy_k=0.0))
