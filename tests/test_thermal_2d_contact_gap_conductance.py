"""Unit tests for CMY plastic-asperity thermal contact & gap conductance."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_2d_contact_gap_conductance import (
    CmyContactSpec,
    solve_cmy_contact_conductance,
)


def test_cmy_contact_pressure_and_fluid_monotonicity() -> None:
    low_p = solve_cmy_contact_conductance(CmyContactSpec(pressure_kpa=50.0))
    high_p = solve_cmy_contact_conductance(CmyContactSpec(pressure_kpa=500.0))
    assert high_p["h_solid_w_m2k"] > low_p["h_solid_w_m2k"]
    assert high_p["r_contact_k_w"] < low_p["r_contact_k_w"]
    assert high_p["add_err"] < 1e-15

    air = solve_cmy_contact_conductance(CmyContactSpec(k_gap_w_mk=0.026))
    assert high_p["h_gap_w_m2k"] > air["h_gap_w_m2k"]


def test_cmy_contact_invalid() -> None:
    with pytest.raises(ValueError, match="hardness"):
        solve_cmy_contact_conductance(CmyContactSpec(hardness_mpa=0.0))
