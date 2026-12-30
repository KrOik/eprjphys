"""Unit tests for 1D nonlinear pulsed copper FVM transient solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pulsed_copper_nonlinear_fvm import (
    PulsedCopperFvmSpec,
    solve_pulsed_copper_nonlinear_fvm,
)


def test_pulsed_copper_energy_conservation() -> None:
    res = solve_pulsed_copper_nonlinear_fvm(PulsedCopperFvmSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["energy_err_rel"] < 1e-11
    assert res["t_peak_c"] > 25.0
    assert res["r_ratio"] > 1.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_pulsed_copper_adiabatic_onderdonk_limit() -> None:
    res = solve_pulsed_copper_nonlinear_fvm(
        PulsedCopperFvmSpec(
            pulse_current_a=25.0,
            pulse_ms=5.0,
            h_sub_w_m2k=0.0,
            adiabatic_ends=True,
            n_steps=80,
        )
    )
    assert res["energy_err_rel"] < 1e-11
    assert res["adiab_err_rel"] is not None and res["adiab_err_rel"] < 1e-4


def test_pulsed_copper_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_pulsed_copper_nonlinear_fvm(PulsedCopperFvmSpec(pulse_ms=0.0))
    with pytest.raises(ValueError):
        solve_pulsed_copper_nonlinear_fvm(PulsedCopperFvmSpec(h_sub_w_m2k=-5.0))
