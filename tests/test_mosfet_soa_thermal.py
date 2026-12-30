"""Tests for power MOSFET linear-mode transient SOA & Spirito instability solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.mosfet_soa_thermal import MosfetSoaSpec, evaluate_mosfet_soa


def test_foster_step_exact_and_thermal_scaling() -> None:
    stages = ((0.2, 0.01), (0.8, 0.5))
    r_dc = 1.0
    t_ms = 50.0
    t_s = t_ms * 1e-3
    res = evaluate_mosfet_soa(
        MosfetSoaSpec(
            v_ds_v=20.0,
            i_d_a=2.0,
            pulse_width_ms=t_ms,
            spirito_alpha_a_per_k=0.0,
            foster_stages=stages,
        )
    )
    assert res["thermal_confidence"] == "verified"
    z_ref = 0.2 * (1.0 - math.exp(-t_s / 0.002)) + 0.8 * (1.0 - math.exp(-t_s / 0.4))
    assert math.isclose(res["z_th_k_w"], z_ref, rel_tol=1e-12)
    assert math.isclose(res["r_th_dc_k_w"], r_dc, rel_tol=1e-12)

    long_res = evaluate_mosfet_soa(
        MosfetSoaSpec(pulse_width_ms=1.0e9, spirito_alpha_a_per_k=0.0, foster_stages=stages)
    )
    assert math.isclose(long_res["z_th_k_w"], r_dc, rel_tol=1e-10)

    hi_v = evaluate_mosfet_soa(
        MosfetSoaSpec(
            v_ds_v=40.0,
            i_d_a=2.0,
            pulse_width_ms=t_ms,
            spirito_alpha_a_per_k=0.0,
            foster_stages=stages,
        )
    )
    assert math.isclose(hi_v["i_limit_thermal_a"], 0.5 * res["i_limit_thermal_a"], rel_tol=1e-12)


def test_spirito_tightens_soa_limit_and_validates() -> None:
    no_sp = evaluate_mosfet_soa(MosfetSoaSpec(v_ds_v=60.0, spirito_alpha_a_per_k=0.0))
    with_sp = evaluate_mosfet_soa(MosfetSoaSpec(v_ds_v=60.0, spirito_alpha_a_per_k=0.05))
    assert with_sp["i_soa_limit_a"] < no_sp["i_soa_limit_a"]
    assert with_sp["limiting_mechanism"] == "spirito_instability"

    with pytest.raises(ValueError):
        evaluate_mosfet_soa(MosfetSoaSpec(t_case_c=160.0, t_j_max_c=150.0))
