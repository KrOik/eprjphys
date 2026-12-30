"""Tests for multi-rail power-sequencing inrush & upstream bus-droop solver."""

from __future__ import annotations

import math

from eprjphys.solvers.power_sequencing_inrush import (
    LoadRailSpec,
    optimize_power_sequence,
    simulate_power_sequencing,
)


def test_single_rail_rc_charging_energy_identity() -> None:
    rail = LoadRailSpec(
        "VDD_CORE",
        t_enable_ms=0.2,
        t_ss_ms=0.0,
        c_load_uf=200.0,
        esr_ohm=0.05,
        r_switch_ohm=0.2,
        i_limit_a=50.0,
        i_steady_a=0.0,
    )
    res = simulate_power_sequencing(
        [rail], v_bus_v=5.0, r_bus_ohm=0.05, c_bus_uf=220.0, duration_ms=5.0, dt_ms=0.01
    )
    assert res["energy_rel"] < 1e-6
    assert res["provenance"]["conservation"]["passed"] is True
    expected_cap_j = 0.5 * 200e-6 * 25.0
    assert math.isclose(res["rails"][0]["cap_energy_j"], expected_cap_j, rel_tol=0.01)


def test_staggered_sequencing_reduces_droop_vs_simultaneous() -> None:
    rails = [
        LoadRailSpec("R1", t_enable_ms=0.0, t_ss_ms=0.2, c_load_uf=470.0, i_limit_a=4.0),
        LoadRailSpec("R2", t_enable_ms=0.0, t_ss_ms=0.2, c_load_uf=470.0, i_limit_a=4.0),
        LoadRailSpec("R3", t_enable_ms=0.0, t_ss_ms=0.2, c_load_uf=330.0, i_limit_a=3.0),
    ]
    sim = simulate_power_sequencing(rails, v_bus_v=5.0, r_bus_ohm=0.25, c_bus_uf=100.0, uvlo_v=4.2)
    opt = optimize_power_sequence(
        rails, v_bus_v=5.0, r_bus_ohm=0.25, c_bus_uf=100.0, uvlo_v=4.2, stagger_step_ms=1.5
    )
    assert sim["energy_rel"] < 1e-6
    assert opt["after_max_droop_v"] < opt["before_max_droop_v"]
    assert opt["droop_reduction_v"] > 0.0
    assert opt["confidence_level"] == "screen_only"
