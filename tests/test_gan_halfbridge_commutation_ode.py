"""Tests for gan_halfbridge_commutation_ode solver (Wave 173)."""

import pytest

from eprjphys.solvers.gan_halfbridge_commutation_ode import (
    GanCommutationSpec,
    solve_gan_commutation_ode,
)


def test_energy_conservation_and_loop_inductance_overshoot() -> None:
    low_l = solve_gan_commutation_ode(GanCommutationSpec(l_loop_nh=4.0))
    hi_l = solve_gan_commutation_ode(GanCommutationSpec(l_loop_nh=16.0))
    assert low_l["confidence_level"] == "verified"
    assert low_l["energy_err_rel"] < 1e-5
    assert hi_l["energy_err_rel"] < 1e-5
    assert hi_l["overshoot_v"] > low_l["overshoot_v"]


def test_invalid_gan_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_gan_commutation_ode(GanCommutationSpec(l_loop_nh=0.0))
