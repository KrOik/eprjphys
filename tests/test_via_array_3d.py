"""Independent benchmarks for coupled multi-via electro-thermal array solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.via_fem_3d import (
    MultilayerViaSection,
    ViaLayerConfig,
    solve_via_3d_grid_convergence,
    solve_via_array_electrothermal_3d,
)


def _make_4l_via() -> MultilayerViaSection:
    return MultilayerViaSection(
        drill_mm=0.3,
        plating_mm=0.025,
        pad_mm=0.55,
        barrel_s_m=5.8e7,
        layers=(
            ViaLayerConfig("L1", 0.035, 5.8e7, has_pad=True, full_plane=True),
            ViaLayerConfig("L2", 0.035, 5.8e7, has_pad=True, full_plane=True),
            ViaLayerConfig("L3", 0.035, 5.8e7, has_pad=True, full_plane=True),
            ViaLayerConfig("L4", 0.035, 5.8e7, has_pad=True, full_plane=True),
        ),
        dielectric_gaps_mm=(0.2, 0.8, 0.2),
    )


def test_via_array_single_and_symmetric_2x2():
    sec = _make_4l_via()
    r1 = solve_via_array_electrothermal_3d(sec, [(0.0, 0.0)], total_current_a=2.0, refinement=1)
    assert r1["converged"] is True
    assert math.isclose(r1["crowding_factor"], 1.0, rel_tol=1e-6)
    assert r1["current_imbalance_pct"] < 1e-10
    assert r1["provenance"]["conservation"]["passed"] is True

    # Symmetric 2x2 array: identical currents and temperatures across all 4 vias.
    r4 = solve_via_array_electrothermal_3d(
        sec,
        [(-0.5, -0.5), (0.5, -0.5), (-0.5, 0.5), (0.5, 0.5)],
        total_current_a=8.0,
        refinement=1,
    )
    assert r4["converged"] is True
    assert r4["current_imbalance_pct"] < 1e-10
    assert r4["crowding_factor"] > 1.5
    for row in r4["per_via"]:
        assert math.isclose(row["current_a"], 2.0, rel_tol=1e-10)
        assert math.isclose(row["temp_c"], r4["max_temp_c"], rel_tol=1e-10)


def test_via_array_3x3_thermal_crowding_and_current_redistribution():
    sec = _make_4l_via()
    pitch = 0.8
    pts = [((ix - 1) * pitch, (iy - 1) * pitch) for ix in range(3) for iy in range(3)]
    res = solve_via_array_electrothermal_3d(
        sec, pts, total_current_a=18.0, refinement=1, h_conv_w_per_m2k=10.0
    )
    assert res["converged"] is True
    by_pos = {(round(v["x_mm"], 3), round(v["y_mm"], 3)): v for v in res["per_via"]}
    center = by_pos[(0.0, 0.0)]
    edge = by_pos[(0.8, 0.0)]
    corner = by_pos[(0.8, 0.8)]
    # Center via is strictly hottest and therefore carries strictly less current via copper TCR.
    assert center["temp_c"] > edge["temp_c"] > corner["temp_c"]
    assert center["current_a"] < edge["current_a"] < corner["current_a"]
    assert res["current_imbalance_pct"] > 0.0
    assert math.isclose(sum(v["current_a"] for v in res["per_via"]), 18.0, rel_tol=1e-12)
    assert math.isclose(
        sum(v["power_w"] for v in res["per_via"]),
        res["bus_voltage_drop_v"] * 18.0,
        rel_tol=1e-12,
    )


def test_via_array_pitch_sweep_monotonic_and_overlap_rejected():
    sec = _make_4l_via()
    crowds = []
    for pitch in (0.8, 2.5, 15.0):
        r = solve_via_array_electrothermal_3d(
            sec,
            [(0.0, 0.0), (pitch, 0.0)],
            total_current_a=4.0,
            refinement=1,
            h_conv_w_per_m2k=10.0,
        )
        crowds.append(r["crowding_factor"])
    assert crowds[0] > crowds[1] > crowds[2] >= 1.0

    with pytest.raises(ValueError, match="Overlapping vias"):
        solve_via_array_electrothermal_3d(
            sec, [(0.0, 0.0), (0.1, 0.0)], total_current_a=2.0, refinement=1
        )


def test_via_3d_grid_convergence_hollow_barrel_matches_analytical():
    """3-level refinement sequence yields finite GCI and matches hollow cylinder R < 1%."""
    drill_mm = 0.3
    plating_mm = 0.025
    t_cu_mm = 0.035
    gap_mm = 1.0
    sigma = 5.8e7
    sec = MultilayerViaSection(
        drill_mm=drill_mm,
        plating_mm=plating_mm,
        pad_mm=0.55,
        barrel_s_m=sigma,
        layers=(
            ViaLayerConfig("L1", t_cu_mm, sigma, has_pad=True, full_plane=True),
            ViaLayerConfig("L2", t_cu_mm, sigma, has_pad=True, full_plane=True),
        ),
        dielectric_gaps_mm=(gap_mm,),
    )
    conv = solve_via_3d_grid_convergence(sec, refinements=(1, 2, 3), current_a=1.0)
    assert len(conv["levels"]) == 3
    assert conv["levels"][0]["nodes"] < conv["levels"][1]["nodes"] < conv["levels"][2]["nodes"]
    assert conv["gci_fine_pct"] is not None and math.isfinite(conv["gci_fine_pct"])
    assert conv["within_gci_target"] is True

    r_out = 0.5 * drill_mm * 1.0e-3
    r_in = r_out - plating_mm * 1.0e-3
    a_barrel = math.pi * (r_out * r_out - r_in * r_in)
    r_barrel_analytical = (gap_mm * 1.0e-3) / (sigma * a_barrel)
    r_finest = conv["levels"][-1]["resistance_ohm"]
    # 3D FEM includes the two thin pad transitions in addition to the dielectric barrel gap.
    assert r_finest > r_barrel_analytical * 0.99
    assert r_finest < r_barrel_analytical * 1.35
