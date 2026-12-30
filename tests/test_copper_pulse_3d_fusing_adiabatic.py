"""Unit tests for 3D necked copper trace transient Joule pulse & fusion FVM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.copper_pulse_3d_fusing_adiabatic import (
    CopperPulse3DFusingSpec,
    solve_copper_pulse_3d_fusing,
)


def test_copper_pulse_3d_uniform_adiabatic_limit() -> None:
    res = solve_copper_pulse_3d_fusing(
        CopperPulse3DFusingSpec(neck_ratio=1.0, current_a=20.0, pulse_ms=2.0)
    )
    assert res["energy_err_rel"] < 1e-11
    assert res["ana_err_rel"] is not None and res["ana_err_rel"] < 1e-2
    assert res["provenance"]["conservation"]["passed"] is True


def test_copper_pulse_3d_neck_concentration_and_zero_current() -> None:
    uni = solve_copper_pulse_3d_fusing(
        CopperPulse3DFusingSpec(neck_ratio=1.0, current_a=25.0, pulse_ms=2.0)
    )
    neck = solve_copper_pulse_3d_fusing(
        CopperPulse3DFusingSpec(neck_ratio=0.5, current_a=25.0, pulse_ms=2.0)
    )
    assert neck["energy_err_rel"] < 1e-10
    assert neck["t_max_c"] > uni["t_max_c"]

    zero = solve_copper_pulse_3d_fusing(CopperPulse3DFusingSpec(current_a=0.0))
    assert zero["energy_err_rel"] == 0.0
    assert abs(zero["t_max_c"] - 25.0) < 1e-12


def test_copper_pulse_3d_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="neck_ratio"):
        solve_copper_pulse_3d_fusing(CopperPulse3DFusingSpec(neck_ratio=0.1))
    with pytest.raises(ValueError, match="positive"):
        solve_copper_pulse_3d_fusing(CopperPulse3DFusingSpec(length_mm=0.0))
