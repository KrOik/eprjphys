"""Tests for complex-load RF impedance matching network synthesizer."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.rf_matching_network import RfMatchSpec, synthesize_rf_matching_network


def test_lossless_matching_exact_for_low_and_high_r_loads() -> None:
    for r_l, x_l in ((15.0, 20.0), (150.0, -40.0), (20.0, -15.0)):
        res = synthesize_rf_matching_network(
            RfMatchSpec(
                r_load_ohm=r_l,
                x_load_ohm=x_l,
                z0_ohm=50.0,
                freq_mhz=2440.0,
                q_inductor=math.inf,
                q_capacitor=math.inf,
            )
        )
        assert res["confidence_level"] == "verified"
        assert res["all_passive"] is True
        assert len(res["solutions"]) >= 2
        for sol in res["solutions"]:
            assert sol["s11_f0_mag"] < 1e-12, sol
            assert sol["z_in_f0_err_ohm"] < 1e-10, sol
            assert math.isclose(sol["max_power_sum"], 1.0, abs_tol=1e-12), sol


def test_finite_q_insertion_loss_and_validation() -> None:
    hi_q = synthesize_rf_matching_network(RfMatchSpec(q_inductor=80.0, q_capacitor=250.0))
    lo_q = synthesize_rf_matching_network(RfMatchSpec(q_inductor=20.0, q_capacitor=250.0))
    assert hi_q["all_passive"] is True
    assert lo_q["all_passive"] is True
    assert lo_q["recommended"]["insertion_loss_f0_db"] > hi_q["recommended"]["insertion_loss_f0_db"]
    assert hi_q["recommended"]["insertion_loss_f0_db"] > 0.0

    with pytest.raises(ValueError):
        synthesize_rf_matching_network(RfMatchSpec(r_load_ohm=0.0))
