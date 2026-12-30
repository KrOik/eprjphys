"""Analytical Middlebrook (1976) verification tests for SMPS input-filter stability."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.solvers.mlcc_derating import mlcc_dc_bias_factor
from eprjphys.solvers.smps_stability import (
    SmpsConverterSpec,
    SmpsFilterSpec,
    design_optimal_rc_damper,
    evaluate_smps_input_stability,
    filter_output_impedance,
    middlebrook_optimal_damper,
)


def test_undamped_lc_peak_impedance_matches_analytical() -> None:
    filt = SmpsFilterSpec(l_f_h=4.7e-6, c_f_f=10.0e-6, r_l_ohm=0.05, r_c_ohm=0.02)
    conv = SmpsConverterSpec(v_in_v=12.0, p_out_w=24.0, efficiency=0.9)
    ev = evaluate_smps_input_stability(filt, conv, f_min_hz=100.0, f_max_hz=1.0e6, n_points=500)
    expected_peak = (filt.z0_ohm * filt.z0_ohm) / (filt.r_l_ohm + filt.r_c_ohm)
    assert math.isclose(ev["peak_z_out_ohm"], expected_peak, rel_tol=0.01)
    assert math.isclose(ev["peak_freq_hz"], filt.f0_hz, rel_tol=0.02)
    assert ev["passivity_ok"] is True


def test_middlebrook_optimal_damper_theorem_exact_check() -> None:
    """Lossless LC with parallel RC damper matches Middlebrook (1976) peak bound < 0.5%."""
    l_f, c_f, n = 10.0e-6, 10.0e-6, 4.0
    d = middlebrook_optimal_damper(l_f, c_f, n)
    f0 = 1.0 / (2.0 * math.pi * math.sqrt(l_f * c_f))
    f_hz = np.geomspace(0.1 * f0, 10.0 * f0, 2000)

    def _peak(r_d: float) -> float:
        fs = SmpsFilterSpec(
            l_f_h=l_f, c_f_f=c_f, r_l_ohm=0.0, r_c_ohm=0.0, c_d_f=d["c_d_f"], r_d_ohm=r_d
        )
        return float(np.max(np.abs(filter_output_impedance(f_hz, fs))))

    p_opt = _peak(d["r_d_opt_ohm"])
    assert math.isclose(p_opt, d["z_out_peak_theoretical_ohm"], rel_tol=0.005)
    assert _peak(0.5 * d["r_d_opt_ohm"]) > p_opt
    assert _peak(2.0 * d["r_d_opt_ohm"]) > p_opt


def test_damper_design_stabilizes_unstable_buck_input_filter() -> None:
    filt = SmpsFilterSpec(l_f_h=4.7e-6, c_f_f=10.0e-6, r_l_ohm=0.04, r_c_ohm=0.01)
    conv = SmpsConverterSpec(v_in_v=12.0, p_out_w=36.0, efficiency=0.90, f_bw_hz=100.0e3)
    design = design_optimal_rc_damper(filt, conv, target_margin_db=6.0)
    assert design["baseline_stable"] is False
    assert design["baseline_margin_db"] < 0.0
    assert design["passed"] is True
    assert design["recommended"]["middlebrook_margin_db"] >= 6.0
    assert design["peak_reduction_db"] > 6.0


def test_mlcc_dc_bias_derating_reduces_middlebrook_margin() -> None:
    c_nom = 10.0e-6
    bias = mlcc_dc_bias_factor(12.0, 16.0, dielectric="X5R", package="0603")
    c_eff = c_nom * bias
    conv = SmpsConverterSpec(v_in_v=12.0, p_out_w=18.0, efficiency=0.90, f_bw_hz=100.0e3)
    ev_nom = evaluate_smps_input_stability(
        SmpsFilterSpec(l_f_h=4.7e-6, c_f_f=c_nom, r_l_ohm=0.05, r_c_ohm=0.02), conv
    )
    ev_der = evaluate_smps_input_stability(
        SmpsFilterSpec(l_f_h=4.7e-6, c_f_f=c_eff, r_l_ohm=0.05, r_c_ohm=0.02), conv
    )
    assert ev_der["z0_ohm"] > ev_nom["z0_ohm"]
    assert ev_der["middlebrook_margin_db"] < ev_nom["middlebrook_margin_db"]


def test_smps_validation_guards() -> None:
    with pytest.raises(ValueError):
        SmpsFilterSpec(l_f_h=-1.0e-6, c_f_f=10.0e-6)
    with pytest.raises(ValueError):
        SmpsConverterSpec(v_in_v=12.0, p_out_w=10.0, efficiency=1.5)
