"""Unit tests for closed-loop 2D FVM trace-width impedance tuning solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.board_trace_impedance_tuning_loop import (
    ImpedanceTuneSpec,
    solve_impedance_tuning_loop,
)


def test_impedance_tuning_converges_and_conserves() -> None:
    res = solve_impedance_tuning_loop(ImpedanceTuneSpec(target_z0_ohm=50.0, initial_width_mm=0.25))
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["converged"] is True
    assert abs(res["residual_ohm"]) <= 0.10
    assert res["max_gauss_err"] < 1e-10
    assert res["max_duality_err"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_impedance_tuning_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_impedance_tuning_loop(ImpedanceTuneSpec(target_z0_ohm=5.0))
    with pytest.raises(ValueError):
        solve_impedance_tuning_loop(ImpedanceTuneSpec(initial_width_mm=0.0))
