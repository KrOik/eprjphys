"""Tests for planar spiral PCB inductor Neumann PEEC solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.planar_spiral_inductor import (
    PlanarSpiralSpec,
    analyze_planar_spiral_inductor,
)


def test_single_turn_square_loop_matches_analytical_grover() -> None:
    side_mm = 10.0
    w_mm = 0.4
    t_mm = 0.035
    spec = PlanarSpiralSpec(
        n_turns=1, outer_diameter_mm=side_mm, trace_width_mm=w_mm, copper_thickness_mm=t_mm
    )
    res = analyze_planar_spiral_inductor(spec)
    assert res["inductance_confidence"] == "verified"
    assert res["matrix_symmetry_err"] < 1e-12
    assert res["min_eigenvalue_spd"] > 0.0

    # Exact Grover rectangular-bar square loop (side s, cross-section w x t, GMD 0.2235*(w+t)):
    # 4*L_self - 4*M_opp = (2*mu0*s/pi) * (ln(s/(w+t)) + 0.72599 + 0.2235*(w+t)/s).
    s_m = (side_mm - w_mm) * 1e-3
    wt_m = (w_mm + t_mm) * 1e-3
    mu0 = 4.0 * math.pi * 1e-7
    l_ref_nh = (
        (2.0 * mu0 * s_m / math.pi)
        * (math.log(s_m / wt_m) + 0.72599 + 0.2235 * (wt_m / s_m))
        * 1e9
    )
    rel_err = abs(res["l_dc_nh"] - l_ref_nh) / l_ref_nh
    assert rel_err < 0.01, f"l_dc={res['l_dc_nh']:.3f} vs ref={l_ref_nh:.3f} nH ({rel_err:.3%})"


def test_turns_scaling_two_layer_coupling_and_validation() -> None:
    r2 = analyze_planar_spiral_inductor(PlanarSpiralSpec(n_turns=2, outer_diameter_mm=12.0))
    r4 = analyze_planar_spiral_inductor(PlanarSpiralSpec(n_turns=4, outer_diameter_mm=12.0))
    r6 = analyze_planar_spiral_inductor(PlanarSpiralSpec(n_turns=6, outer_diameter_mm=12.0))
    assert r2["l_dc_nh"] < r4["l_dc_nh"] < r6["l_dc_nh"]
    assert r2["f_srf_mhz"] > r4["f_srf_mhz"] > r6["f_srf_mhz"]

    r4_2l = analyze_planar_spiral_inductor(
        PlanarSpiralSpec(n_turns=4, outer_diameter_mm=12.0, n_layers=2, layer_gap_mm=0.2)
    )
    # Series-aiding 2-layer stacked coil exhibits strictly positive mutual coupling > 2x.
    assert r4_2l["l_dc_nh"] > 2.0 * r4["l_dc_nh"]
    assert r4_2l["matrix_symmetry_err"] < 1e-12
    assert r4_2l["min_eigenvalue_spd"] > 0.0

    with pytest.raises(ValueError):
        analyze_planar_spiral_inductor(
            PlanarSpiralSpec(n_turns=15, outer_diameter_mm=10.0, trace_width_mm=0.4)
        )
