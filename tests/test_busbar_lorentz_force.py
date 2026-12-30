"""Tests for high-current busbar short-circuit Lorentz force & bending stress solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.busbar_lorentz_force import BusbarFaultSpec, evaluate_busbar_lorentz_force


def test_far_field_thin_wire_limit_and_quadratic_current_scaling() -> None:
    d_mm = 200.0
    span_mm = 100.0
    i_pk = 1000.0
    res = evaluate_busbar_lorentz_force(
        BusbarFaultSpec(
            i_peak_a=i_pk,
            bar_thickness_mm=1.0,
            bar_height_mm=1.0,
            spacing_mm=d_mm,
            span_mm=span_mm,
        )
    )
    assert res["lorentz_confidence"] == "verified"
    assert abs(res["dwight_ks"] - 1.0) < 1e-4
    mu0 = 4.0 * math.pi * 1e-7
    f_ref = (mu0 / (2.0 * math.pi)) * (i_pk * i_pk) / (d_mm * 1e-3) * (span_mm * 1e-3)
    assert math.isclose(res["f_peak_n"], f_ref, rel_tol=1e-4)

    res_2x = evaluate_busbar_lorentz_force(
        BusbarFaultSpec(
            i_peak_a=2.0 * i_pk,
            bar_thickness_mm=1.0,
            bar_height_mm=1.0,
            spacing_mm=d_mm,
            span_mm=span_mm,
        )
    )
    assert math.isclose(res_2x["f_peak_n"], 4.0 * res["f_peak_n"], rel_tol=1e-12)


def test_support_bending_ratio_span_scaling_and_validation() -> None:
    ff = evaluate_busbar_lorentz_force(
        BusbarFaultSpec(i_peak_a=5000.0, span_mm=80.0, support_type="fixed_fixed")
    )
    ss = evaluate_busbar_lorentz_force(
        BusbarFaultSpec(i_peak_a=5000.0, span_mm=80.0, support_type="simply_supported")
    )
    ff_2l = evaluate_busbar_lorentz_force(
        BusbarFaultSpec(i_peak_a=5000.0, span_mm=160.0, support_type="fixed_fixed")
    )
    assert math.isclose(ff["sigma_bend_mpa"], (2.0 / 3.0) * ss["sigma_bend_mpa"], rel_tol=1e-12)
    assert math.isclose(ff_2l["sigma_bend_mpa"], 4.0 * ff["sigma_bend_mpa"], rel_tol=1e-12)

    with pytest.raises(ValueError):
        evaluate_busbar_lorentz_force(BusbarFaultSpec(bar_thickness_mm=10.0, spacing_mm=8.0))
