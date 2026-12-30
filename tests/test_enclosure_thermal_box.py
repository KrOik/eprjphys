"""Tests for coupled nonlinear PCB-to-enclosure steady-state thermal network."""

from __future__ import annotations

import pytest

from eprjphys.solvers.enclosure_thermal_box import (
    EnclosureThermalSpec,
    solve_enclosure_thermal_box,
)


def test_enclosure_conservation_material_and_ventilation_trends() -> None:
    alu = solve_enclosure_thermal_box(
        EnclosureThermalSpec(power_w=15.0, wall_material="aluminum", vent_airflow_cfm=0.0)
    )
    plastic = solve_enclosure_thermal_box(
        EnclosureThermalSpec(power_w=15.0, wall_material="abs_plastic", vent_airflow_cfm=0.0)
    )
    vented = solve_enclosure_thermal_box(
        EnclosureThermalSpec(power_w=15.0, wall_material="aluminum", vent_airflow_cfm=5.0)
    )
    hi_pwr = solve_enclosure_thermal_box(
        EnclosureThermalSpec(power_w=30.0, wall_material="aluminum", vent_airflow_cfm=0.0)
    )

    for res in (alu, plastic, vented, hi_pwr):
        assert res["converged"] is True
        assert res["confidence_level"] == "screen_only"
        assert res["global_energy_rel"] < 1e-10
        assert res["max_nodal_rel"] < 1e-10
        assert res["provenance"]["conservation"]["passed"] is True

    assert alu["t_air_int_c"] < plastic["t_air_int_c"]
    assert alu["t_pcb_avg_c"] < plastic["t_pcb_avg_c"]
    assert vented["t_air_int_c"] < alu["t_air_int_c"]
    assert vented["t_pcb_avg_c"] < alu["t_pcb_avg_c"]
    assert vented["q_vent_w"] > 0.0
    assert hi_pwr["t_air_int_c"] > alu["t_air_int_c"]

    with pytest.raises(ValueError):
        solve_enclosure_thermal_box(EnclosureThermalSpec(eps_pcb=1.5))
