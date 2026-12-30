"""Unit tests for variable-step adaptive TR-BDF2 transient thermal integrator."""

from __future__ import annotations

import pytest

from eprjphys.solvers.transient_thermal_bdf2_adaptive import (
    TrBdf2ThermalSpec,
    solve_transient_thermal_trbdf2,
)


def test_trbdf2_adaptive_accuracy_and_second_order() -> None:
    res = solve_transient_thermal_trbdf2(TrBdf2ThermalSpec())
    assert res["conv_order"] > 1.85
    assert res["adapt_err_rel"] < 0.01
    assert res["energy_err_rel"] < 0.02
    assert res["t_junction_c"] > 25.0
    assert res["steps_accepted"] > 0
    assert res["provenance"]["conservation"]["passed"] is True


def test_trbdf2_zero_power_and_invalid() -> None:
    zero = solve_transient_thermal_trbdf2(TrBdf2ThermalSpec(power_w=0.0))
    assert zero["t_junction_c"] == 25.0
    assert zero["energy_err_rel"] == 0.0
    with pytest.raises(ValueError, match="positive"):
        solve_transient_thermal_trbdf2(TrBdf2ThermalSpec(c_nodes_j_k=(0.0, 0.5, 1.0)))
    with pytest.raises(ValueError, match="t_end_s"):
        solve_transient_thermal_trbdf2(TrBdf2ThermalSpec(t_end_s=0.0))
