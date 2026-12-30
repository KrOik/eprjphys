"""Unit tests for SAC305 BGA solder-joint Garofalo viscoplastic creep ODE solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.solder_joint_viscoplastic_creep_ode import (
    SolderCreepSpec,
    solve_solder_viscoplastic_creep,
)


def test_solder_creep_default_and_provenance() -> None:
    res = solve_solder_viscoplastic_creep(SolderCreepSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "screen_only"
    assert res["creep_work_mj_m3"] > 0.0
    assert res["max_shear_mpa"] > 0.0
    assert res["cycles_to_failure"] is not None and res["cycles_to_failure"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_solder_creep_isothermal_zero_stress_identity() -> None:
    res = solve_solder_viscoplastic_creep(SolderCreepSpec(t_min_c=25.0, t_max_c=25.0))
    assert res["creep_work_mj_m3"] == 0.0
    assert res["max_shear_mpa"] == 0.0
    assert res["cycles_to_failure"] is None


def test_solder_creep_thermal_swing_monotonicity() -> None:
    mild = solve_solder_viscoplastic_creep(SolderCreepSpec(t_min_c=0.0, t_max_c=85.0))
    harsh = solve_solder_viscoplastic_creep(SolderCreepSpec(t_min_c=-40.0, t_max_c=125.0))
    assert harsh["creep_work_mj_m3"] > mild["creep_work_mj_m3"]
    assert harsh["cycles_to_failure"] < mild["cycles_to_failure"]


def test_solder_creep_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_solder_viscoplastic_creep(SolderCreepSpec(dnp_mm=0.0))
    with pytest.raises(ValueError, match="t_max_c >= t_min_c"):
        solve_solder_viscoplastic_creep(SolderCreepSpec(t_min_c=100.0, t_max_c=50.0))
    with pytest.raises(ValueError, match="positive"):
        solve_solder_viscoplastic_creep(SolderCreepSpec(ramp_min=0.0))
