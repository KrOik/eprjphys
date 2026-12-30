"""Unit tests for multi-body STEP thermal resistance assembly & real STEP hook."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.step_multibody_thermal_assembly import (
    StepMultibodyThermalSpec,
    solve_step_multibody_thermal_assembly,
)


def test_step_multibody_energy_conservation_and_series_limit() -> None:
    res = solve_step_multibody_thermal_assembly(StepMultibodyThermalSpec())
    assert res["energy_err_rel"] < 1e-12
    assert res["t_junction_c"] > res["t_heatsink_c"] > 25.0
    assert res["provenance"]["conservation"]["passed"] is True

    # Pure 1D series limit (negligible top-case leakage).
    ser = solve_step_multibody_thermal_assembly(
        StepMultibodyThermalSpec(r_case_top_amb_k_w=1e12)
    )
    r_expected = (
        1.2 + 0.8 + ser["r_tim_k_w"] + 1.5 + 3.2 + 0.6 + 4.5
    )
    assert math.isclose(ser["r_ja_eff_k_w"], r_expected, rel_tol=1e-9)


def test_step_multibody_area_sensitivity_and_zero_power() -> None:
    small = solve_step_multibody_thermal_assembly(
        StepMultibodyThermalSpec(contact_area_mm2=0.4)
    )
    large = solve_step_multibody_thermal_assembly(
        StepMultibodyThermalSpec(contact_area_mm2=1.2)
    )
    assert large["t_junction_c"] < small["t_junction_c"]

    zero = solve_step_multibody_thermal_assembly(StepMultibodyThermalSpec(power_w=0.0))
    assert zero["t_junction_c"] == 25.0 and zero["energy_err_rel"] == 0.0


def test_step_multibody_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="contact_area_mm2"):
        solve_step_multibody_thermal_assembly(StepMultibodyThermalSpec(contact_area_mm2=0.0))
    with pytest.raises(ValueError, match="TIM"):
        solve_step_multibody_thermal_assembly(StepMultibodyThermalSpec(tim_k_w_mk=0.0))


def test_step_multibody_real_step_file() -> None:
    from eprjphys.services.step_contact import run_step_multibody_thermal_from_file

    res = run_step_multibody_thermal_from_file("tests/fixtures/public/thermal_feet.step")
    assert res["contact_source"] == "step_brep_extracted"
    assert res["step_face_count"] == 3
    assert res["contact_area_mm2"] > 0.5
    assert res["energy_err_rel"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True
