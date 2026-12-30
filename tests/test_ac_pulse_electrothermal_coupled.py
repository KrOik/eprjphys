"""Unit tests for self-consistent AC proximity + nonlinear pulsed thermal solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.ac_pulse_electrothermal_coupled import (
    AcPulseElectroThermalSpec,
    solve_ac_pulse_electrothermal,
)


def test_ac_pulse_electrothermal_coupling_and_conservation() -> None:
    res = solve_ac_pulse_electrothermal(AcPulseElectroThermalSpec(freq_mhz=5.0))
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["f_prox_converged"] > 1.05
    assert res["t_peak_coupled_c"] > res["t_peak_dc_c"]
    assert res["ac_temp_penalty_k"] > 0.0
    assert res["max_mqs_err"] < 1e-11
    assert res["max_th_err"] < 1e-11
    assert res["provenance"]["conservation"]["passed"] is True


def test_ac_pulse_electrothermal_dc_limit() -> None:
    res = solve_ac_pulse_electrothermal(AcPulseElectroThermalSpec(freq_mhz=0.0))
    assert res["f_prox_converged"] == pytest.approx(1.0, abs=1e-12)
    assert res["ac_temp_penalty_k"] == pytest.approx(0.0, abs=1e-9)


def test_ac_pulse_electrothermal_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_ac_pulse_electrothermal(AcPulseElectroThermalSpec(freq_mhz=-1.0))
