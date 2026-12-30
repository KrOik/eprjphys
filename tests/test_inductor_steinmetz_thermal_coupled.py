"""Unit tests for coupled iGSE ferrite core loss, copper loss & thermal runaway."""

from __future__ import annotations

import pytest

from eprjphys.solvers.inductor_steinmetz_thermal_coupled import (
    InductorSteinmetzThermalSpec,
    solve_inductor_steinmetz_thermal,
)


def test_inductor_steinmetz_default_energy_and_igse_equiv() -> None:
    res = solve_inductor_steinmetz_thermal(InductorSteinmetzThermalSpec())
    assert res["converged"] is True
    assert res["thermal_runaway"] is False
    assert res["energy_err_rel"] < 1e-10
    assert res["sin_igse_err_rel"] < 1e-4
    assert res["temp_eq_c"] > 40.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_inductor_steinmetz_zero_excitation_ambient_identity() -> None:
    res = solve_inductor_steinmetz_thermal(
        InductorSteinmetzThermalSpec(b_ac_peak_t=0.0, i_rms_a=0.0, t_amb_c=35.0)
    )
    assert res["converged"] is True
    assert res["temp_eq_c"] == 35.0
    assert res["p_total_w"] == 0.0
    assert res["energy_err_rel"] == 0.0


def test_inductor_steinmetz_runaway_and_invalid() -> None:
    hot = solve_inductor_steinmetz_thermal(
        InductorSteinmetzThermalSpec(r_th_k_w=120.0, i_rms_a=12.0, b_ac_peak_t=0.14)
    )
    assert hot["thermal_runaway"] is True
    assert hot["confidence_level"] == "screen_only"
    with pytest.raises(ValueError, match="positive"):
        solve_inductor_steinmetz_thermal(InductorSteinmetzThermalSpec(freq_khz=0.0))
    with pytest.raises(ValueError, match="Duty cycle"):
        solve_inductor_steinmetz_thermal(InductorSteinmetzThermalSpec(duty=1.0))
