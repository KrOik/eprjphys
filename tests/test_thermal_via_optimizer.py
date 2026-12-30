"""Independent benchmarks for EPAD thermal-via array evaluator and DFM stitching optimizer."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.thermal_via_optimizer import (
    evaluate_thermal_via_array,
    optimize_epad_via_array,
)
from eprjphys.solvers.via_fem_3d import MultilayerViaSection, ViaLayerConfig


def _make_4l_thermal_via() -> MultilayerViaSection:
    return MultilayerViaSection(
        drill_mm=0.25,
        plating_mm=0.025,
        pad_mm=0.45,
        barrel_s_m=5.8e7,
        layers=(
            ViaLayerConfig("L1", 0.035, 5.8e7, has_pad=True, full_plane=True),
            ViaLayerConfig("L2", 0.035, 5.8e7, has_pad=True, full_plane=True),
            ViaLayerConfig("L3", 0.035, 5.8e7, has_pad=True, full_plane=True),
            ViaLayerConfig("L4", 0.035, 5.8e7, has_pad=True, full_plane=True),
        ),
        dielectric_gaps_mm=(0.2, 0.8, 0.2),
    )


def test_isothermal_epad_single_2x2_and_3x3_heat_sharing():
    sec = _make_4l_thermal_via()
    r1 = evaluate_thermal_via_array(sec, [(0.0, 0.0)], power_w=1.0)
    assert math.isclose(r1["r_th_eff_k_w"], r1["single_via_r_th_k_w"], rel_tol=1e-12)
    assert math.isclose(r1["efficiency"], 1.0, rel_tol=1e-12)
    assert r1["energy_rel_error"] < 1e-12

    r4 = evaluate_thermal_via_array(
        sec, [(-0.5, -0.5), (0.5, -0.5), (-0.5, 0.5), (0.5, 0.5)], power_w=2.0
    )
    assert r4["efficiency"] < 1.0
    for row in r4["per_via"]:
        assert math.isclose(row["heat_w"], 0.5, rel_tol=1e-12)

    # 3x3 isothermal EPAD: corner vias draw strictly more heat than edge vias than center via.
    pts = [((ix - 1) * 0.9, (iy - 1) * 0.9) for ix in range(3) for iy in range(3)]
    r9 = evaluate_thermal_via_array(sec, pts, power_w=1.5, pad_boundary_mode="isothermal_pad")
    assert r9["energy_rel_error"] < 1e-12
    by_p = {(round(v["x_mm"], 2), round(v["y_mm"], 2)): v for v in r9["per_via"]}
    assert by_p[(0.9, 0.9)]["heat_w"] > by_p[(0.9, 0.0)]["heat_w"] > by_p[(0.0, 0.0)]["heat_w"]


def test_optimize_epad_via_array_dfm_and_target_reachability():
    sec = _make_4l_thermal_via()
    r1 = evaluate_thermal_via_array(sec, [(0.0, 0.0)], power_w=1.0)
    achievable_dt = r1["delta_t_k"] * 0.72
    opt = optimize_epad_via_array(
        sec,
        pad_w_mm=5.0,
        pad_h_mm=5.0,
        power_w=1.0,
        target_delta_t_k=achievable_dt,
        min_pitch_mm=0.9,
        edge_clearance_mm=0.45,
        pattern="both",
    )
    assert opt["target_met"] is True
    assert opt["recommended_delta_t_k"] <= achievable_dt
    assert opt["recommended_n_vias"] >= 2
    pts = opt["recommended_positions_mm"]
    for x, y in pts:
        assert abs(x) <= 2.5 - 0.45 + 1e-9
        assert abs(y) <= 2.5 - 0.45 + 1e-9
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            assert math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1]) >= 0.9 - 1e-6

    # Diminishing-returns curve checks: strictly lower R_th at max N than N=1.
    assert opt["r_th_curve"][-1]["r_th_k_w"] < opt["r_th_curve"][0]["r_th_k_w"]
    assert opt["r_th_curve"][-1]["efficiency"] < opt["r_th_curve"][0]["efficiency"]

    # Physically unachievable target reports target_met=False honestly.
    unreach = optimize_epad_via_array(
        sec,
        pad_w_mm=3.0,
        pad_h_mm=3.0,
        power_w=10.0,
        target_delta_t_k=1.0,
        min_pitch_mm=0.9,
        edge_clearance_mm=0.45,
    )
    assert unreach["target_met"] is False
    with pytest.raises(ValueError, match="too small"):
        optimize_epad_via_array(
            sec,
            pad_w_mm=0.5,
            pad_h_mm=0.5,
            power_w=1.0,
            target_delta_t_k=20.0,
            edge_clearance_mm=0.4,
        )


def test_board_optimize_epad_vias_synthetic_and_demo():
    from eprjphys.adapters import load_board
    from eprjphys.core.ir import (
        BoardGeometry,
        BoardOutline,
        Component,
        CopperPolygon,
        Pad,
        StackupLayer,
        Via,
    )
    from eprjphys.demo import demo_board_path
    from eprjphys.solvers.thermal_via_optimizer import board_optimize_epad_vias

    stackup = [
        StackupLayer(
            name="TopLayer", index=0, kind="copper", thickness_m=35e-6, material="copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
        StackupLayer(
            name="Diel1", index=1, kind="dielectric", thickness_m=0.2e-3, material="fr4"
        ),
        StackupLayer(
            name="Inner1", index=2, kind="copper", thickness_m=35e-6, material="copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
        StackupLayer(
            name="Core", index=3, kind="dielectric", thickness_m=1.1e-3, material="fr4"
        ),
        StackupLayer(
            name="BottomLayer", index=4, kind="copper", thickness_m=35e-6, material="copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
    ]
    board = BoardGeometry(
        name="qfn_epad",
        stackup=stackup,
        outline=BoardOutline(exterior_mm=[(0, 0), (20, 0), (20, 20), (0, 20)]),
        polygons=[
            CopperPolygon(
                layer="TopLayer",
                net="GND",
                exterior_mm=[(7.5, 7.5), (12.5, 7.5), (12.5, 12.5), (7.5, 12.5)],
            )
        ],
        pads=[
            Pad(
                refdes="U1",
                pin="EP",
                net="GND",
                layer="TopLayer",
                x_mm=10.0,
                y_mm=10.0,
                width_mm=5.0,
                height_mm=5.0,
            )
        ],
        components=[
            Component(refdes="U1", component_id="U1", layer="TopLayer", x_mm=10.0, y_mm=10.0)
        ],
        vias=[
            Via(
                net="GND",
                x_mm=10.0,
                y_mm=10.0,
                drill_mm=0.25,
                pad_mm=0.45,
                start_layer="TopLayer",
                end_layer="BottomLayer",
            )
        ],
    )
    res = board_optimize_epad_vias(board, "U1", power_w=1.0, target_delta_t_k=15.0)
    assert res["baseline_n_vias"] == 1
    assert res["baseline_r_th_k_w"] is not None
    assert res["recommended_r_th_k_w"] <= res["baseline_r_th_k_w"]
    assert res["provenance"]["material_basis"] == "design_verified"

    demo = load_board(demo_board_path())
    ref = next(
        c.refdes
        for c in demo.components
        if any(p.refdes == c.refdes and p.is_conductive for p in demo.pads)
    )
    d_res = board_optimize_epad_vias(demo, ref, power_w=0.2, target_delta_t_k=20.0)
    assert d_res["recommended_n_vias"] >= 1
