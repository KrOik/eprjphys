"""Analytical benchmarks for causal Foster skin-loss line & coupled 2-line IBIS crosstalk."""

from __future__ import annotations

import math

import numpy as np

from eprjphys.solvers.ibis_parser import parse_ibis
from eprjphys.solvers.ibis_transient import (
    SwitchingWeights,
    solve_ibis_coupled_transient,
    solve_ibis_transient,
    synthesize_foster_skin_network,
)
from eprjphys.solvers.si_line_rlgc import LineSpec

_LINEAR_CMOS_50 = """
[IBIS Ver] 7.2
[Component] DRV_M
[Model] CMOS_Z
Model_type Output
C_comp  0.0pF  0.0pF  0.0pF
[Voltage Range] 3.0V 2.7V 3.3V
[Pullup]
-1.0  0.0204124145  0.02  0.02
 0.0  0.0           0.0   0.0
 3.0 -0.0612372436 -0.06 -0.06
 4.0 -0.0816496581 -0.08 -0.08
[Pulldown]
-1.0 -0.0204124145 -0.02 -0.02
 0.0  0.0           0.0   0.0
 3.0  0.0612372436  0.06  0.06
 4.0  0.0816496581  0.08  0.08
[Ramp]
dV/dt_r 1.8/0.05n  1.5/0.08n  2.0/0.04n
dV/dt_f 1.8/0.05n  1.5/0.08n  2.0/0.04n
R_load  50ohm
"""


def test_foster_skin_network_passive_and_causal_attenuation():
    spec = LineSpec(
        length_mm=150.0,
        z0_ohm=50.0,
        eps_eff=3.2,
        width_mm=0.12,
        t_mm=0.018,
        roughness="standard_ed",
    )
    foster = synthesize_foster_skin_network(spec)
    assert foster["passive"] is True
    assert all(r >= 0.0 for r in foster["r_branches_ohm"])
    assert all(l_val >= 0.0 for l_val in foster["l_branches_h"])
    assert foster["fit_rel_err"] < 0.05

    doc = parse_ibis(_LINEAR_CMOS_50)
    driver = doc.resolve_model("CMOS_Z")[0]
    sw = SwitchingWeights(
        times_s=np.array([0.0, 20e-12]),
        k_pullup=np.array([0.0, 1.0]),
        k_pulldown=np.array([1.0, 0.0]),
        edge="rising",
        corner="typ",
        extraction_mode="dual_waveform",
        fixture_reproduction_max_err_v=0.0,
    )
    berg = solve_ibis_transient(
        driver, z0_ohm=50.0, delay_s=spec.delay_s, load_ohm=50.0,
        line_model="bergeron", switching_weights=sw, dt_s=10e-12, t_stop_s=2.5e-9,
    )
    rlgc = solve_ibis_transient(
        driver, z0_ohm=50.0, delay_s=spec.delay_s, load_ohm=50.0,
        line_r_dc_ohm=foster["r_dc_total_ohm"],
        line_model="rlgc", rlgc_sections=24, switching_weights=sw, dt_s=10e-12, t_stop_s=2.5e-9,
    )
    causal = solve_ibis_transient(
        driver, z0_ohm=50.0, delay_s=spec.delay_s, load_ohm=50.0,
        line_model="lossy_causal", line_spec=spec, rlgc_sections=24,
        switching_weights=sw, dt_s=10e-12, t_stop_s=2.5e-9,
    )
    assert causal["foster_skin"] is not None
    assert causal["max_kcl_residual_a"] < 1e-10
    assert causal["provenance"]["conservation"]["passed"] is True
    # Causal skin+dielectric loss slows edge and lowers peak early amplitude vs DC-only RLGC.
    t_edge_causal = causal["metrics"]["transition_20_80_ns"]
    t_edge_rlgc = rlgc["metrics"]["transition_20_80_ns"]
    assert t_edge_causal is not None and t_edge_rlgc is not None
    assert t_edge_causal > t_edge_rlgc
    assert causal["metrics"]["v_peak_max_v"] <= berg["metrics"]["v_peak_max_v"] + 1e-3


def test_coupled_stripline_exact_next_and_zero_fext():
    """Homogeneous stripline matched to sqrt(Z0e*Z0o): exact NEXT, zero FEXT."""
    ze, zo = 60.0, 40.0
    zc = math.sqrt(ze * zo)  # 48.98979485566356 Ohm (matches CMOS_Z output R_out!)
    doc = parse_ibis(_LINEAR_CMOS_50)
    driver = doc.resolve_model("CMOS_Z")[0]
    sw = SwitchingWeights(
        times_s=np.array([0.0, 20e-12]),
        k_pullup=np.array([0.0, 1.0]),
        k_pulldown=np.array([1.0, 0.0]),
        edge="rising",
        corner="typ",
        extraction_mode="dual_waveform",
        fixture_reproduction_max_err_v=0.0,
    )
    res = solve_ibis_coupled_transient(
        driver,
        edge="rising",
        victim_mode="quiet_low",
        z0_even_ohm=ze,
        z0_odd_ohm=zo,
        delay_even_s=0.5e-9,
        delay_odd_s=0.5e-9,
        load_ohm=zc,
        load_v=0.0,
        switching_weights=sw,
        dt_s=10e-12,
        t_pre_s=0.1e-9,
        t_stop_s=2.0e-9,
    )
    # Exact analytical NEXT plateau for matched homogeneous coupled pair:
    # V_next = (sqrt(Z0e) - sqrt(Z0o)) / (sqrt(Z0e) + sqrt(Z0o)) * (V_dd / 2)
    expected_next = ((math.sqrt(ze) - math.sqrt(zo)) / (math.sqrt(ze) + math.sqrt(zo))) * 1.5
    assert math.isclose(res["next_peak_v"], expected_next, abs_tol=2e-4), (
        f"Got NEXT={res['next_peak_v']:.6f} V, expected {expected_next:.6f} V"
    )
    assert res["fext_peak_v"] < 1e-5
    assert res["max_kcl_residual_a"] < 1e-10
    assert res["provenance"]["conservation"]["passed"] is True


def test_coupled_microstrip_fext_and_differential_switching():
    ze, zo = 62.0, 38.0
    zc = math.sqrt(ze * zo)
    doc = parse_ibis(_LINEAR_CMOS_50)
    driver = doc.resolve_model("CMOS_Z")[0]
    res_se = solve_ibis_coupled_transient(
        driver,
        edge="rising",
        victim_mode="quiet_low",
        z0_even_ohm=ze,
        z0_odd_ohm=zo,
        delay_even_s=0.55e-9,
        delay_odd_s=0.45e-9,
        load_ohm=zc,
        t_stop_s=2.0e-9,
    )
    # Inhomogeneous microstrip (t_de != t_do) MUST generate nonzero FEXT!
    assert res_se["fext_peak_v"] > 0.05
    assert res_se["next_peak_v"] > 0.05
    assert res_se["max_kcl_residual_a"] < 1e-10

    res_diff = solve_ibis_coupled_transient(
        driver,
        edge="rising",
        victim_mode="differential",
        z0_even_ohm=ze,
        z0_odd_ohm=zo,
        delay_even_s=0.5e-9,
        delay_odd_s=0.5e-9,
        load_ohm=zc,
        t_stop_s=2.0e-9,
    )
    assert res_diff["diff_swing_v"] > 2.5
    assert res_diff["max_kcl_residual_a"] < 1e-10
