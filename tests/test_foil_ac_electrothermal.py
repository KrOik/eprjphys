"""Independent benchmarks for 2D AC electro-thermal coupled copper loss solver."""

from __future__ import annotations

import math

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.foil_ac_2d import (
    Conductor2D,
    board_trace_ac_thermal_study,
    solve_ac_electrothermal_2d,
)
from eprjphys.solvers.multiphysics_core import copper_resistivity


def test_ac_electrothermal_dc_1d_slab_analytical():
    """Wide uniform-heating copper slab at DC matches exact 1D convection formula."""
    w_mm = 40.0
    t_mm = 0.035
    h_top = 15.0
    h_bot = 15.0
    amb_c = 25.0
    i_rms = 25.0

    sig = Conductor2D(
        name="wide_slab",
        x_min_mm=-0.5 * w_mm,
        x_max_mm=0.5 * w_mm,
        z_min_mm=0.0,
        z_max_mm=t_mm,
        role="signal",
        current_rms_a=i_rms,
    )
    res = solve_ac_electrothermal_2d(
        [sig],
        frequency_hz=0.0,
        ambient_c=amb_c,
        h_top_w_m2k=h_top,
        h_bot_w_m2k=h_bot,
        lateral_margin_mm=0.0,
        include_radiation=False,
        roughness_model="smooth",
        roughness="smooth",
        cells_per_skin=3.0,
        max_iter=20,
        tol_c=1e-3,
    )
    assert res["converged"] is True
    assert res["thermal_balance_rel"] < 1e-6
    # Analytical 1D self-consistent temperature: q' = I^2 * rho(T) / (w * t) = (h_t + h_b) * w * dT
    w_m = w_mm * 1e-3
    t_m = t_mm * 1e-3
    rho_hot = copper_resistivity(res["peak_temp_c"])
    expected_dt = (i_rms * i_rms * rho_hot / (w_m * t_m)) / ((h_top + h_bot) * w_m)
    assert math.isclose(res["delta_t_k"], expected_dt, rel_tol=0.01)


def test_ac_electrothermal_skin_effect_sqrt_rho_sensitivity():
    """At strong skin effect (delta << t), R_ac grows slower than rho(T) (~sqrt(rho))."""
    sig = Conductor2D(
        name="trace",
        x_min_mm=-0.25,
        x_max_mm=0.25,
        z_min_mm=0.0,
        z_max_mm=0.070,
        role="signal",
        current_rms_a=12.0,
    )
    ret = Conductor2D(
        name="ret",
        x_min_mm=-2.0,
        x_max_mm=2.0,
        z_min_mm=-0.27,
        z_max_mm=-0.20,
        role="return",
        current_rms_a=-12.0,
    )
    res = solve_ac_electrothermal_2d(
        [sig, ret],
        frequency_hz=1.0e8,  # skin depth ~ 6.6 um << 70 um copper thickness
        ambient_c=25.0,
        h_top_w_m2k=10.0,
        h_bot_w_m2k=10.0,
        include_radiation=True,
        roughness_model="smooth",
        roughness="smooth",
        cells_per_skin=4.0,
        max_iter=20,
        tol_c=0.02,
    )
    assert res["converged"] is True
    assert res["closed_loop"] is True
    assert res["hot_rac_ohm_m"] > res["cold_rac_ohm_m"]
    assert res["thermal_balance_rel"] < 1e-6

    t_sig = res["per_conductor_temps_c"][0]["temp_c"]
    rho_ratio = copper_resistivity(t_sig) / copper_resistivity(25.0)
    rac_ratio = res["hot_rac_ohm_m"] / res["cold_rac_ohm_m"]
    sensitivity = (rac_ratio - 1.0) / max(rho_ratio - 1.0, 1e-9)
    assert 0.25 < sensitivity < 0.75, (
        f"Expected sqrt(rho) skin-effect sensitivity ~0.5, got {sensitivity:.3f}"
    )
    assert res["provenance"]["conservation"]["passed"] is True


def test_nonuniform_loss_projection_conserves_power():
    """Conservative overlap projection preserves exact total power (< 1e-12 rel)."""
    import numpy as np

    from eprjphys.solvers.foil_ac_2d import _overlap_weights_1d, _solve_thermal_2d_cross_section

    w = _overlap_weights_1d(
        np.array([0.0, 0.3, 0.7]),
        np.array([0.3, 0.7, 1.0]),
        np.array([0.0, 0.5, 1.0]),
    )
    assert np.allclose(w.sum(axis=1), 1.0, atol=1e-14)
    assert math.isclose(w[1, 0], 0.5, abs_tol=1e-14)
    assert math.isclose(w[1, 1], 0.5, abs_tol=1e-14)

    sig = Conductor2D("sig", -0.5, 0.5, 0.0, 0.070, "signal", 10.0)
    ret = Conductor2D("ret", -2.0, 2.0, -0.27, -0.20, "return", -10.0)
    # Heavily skewed edge loss toward x = -0.5 mm (left edge).
    skewed_rec = {
        "x0_mm": np.array([-0.5, 0.0]),
        "x1_mm": np.array([0.0, 0.5]),
        "z0_mm": np.array([0.0, 0.0]),
        "z1_mm": np.array([0.070, 0.070]),
        "q_w_m": np.array([9.0, 1.0]),
    }
    _tn, _cm, _pk, bal, p_in, _tt, _tb, x_mm, z_mm, t_grid, mode = _solve_thermal_2d_cross_section(
        [sig, ret],
        [10.0, 2.0],
        [25.0, 25.0],
        ambient_c=25.0,
        h_top_w_m2k=10.0,
        h_bot_w_m2k=10.0,
        k_diel_xy=0.35,
        k_diel_z=0.30,
        z_bot_mm=-0.27,
        z_top_mm=0.070,
        lateral_margin_mm=4.0,
        emissivity=0.85,
        include_radiation=False,
        cond_elem_losses=[skewed_rec, None],
    )
    assert mode == "nonuniform_overlap"
    assert math.isclose(p_in, 12.0, rel_tol=1e-12)
    assert bal < 1e-6
    assert t_grid.shape == (len(x_mm) - 1, len(z_mm) - 1)


def test_dielectric_loss_monotonic_and_thermal_field():
    """Dielectric loss adds monotonically to total loss and peak temperature with 2D field."""
    sig = Conductor2D("sig", -0.15, 0.15, 0.0, 0.035, "signal", 0.5)
    ret = Conductor2D("ret", -2.0, 2.0, -0.235, -0.20, "return", -0.5)
    common = dict(
        frequency_hz=1.0e9,
        ambient_c=25.0,
        h_top_w_m2k=10.0,
        h_bot_w_m2k=10.0,
        include_radiation=False,
        roughness_model="smooth",
        roughness="smooth",
        cells_per_skin=3.0,
        nonuniform_loss_projection=True,
        include_thermal_field=True,
    )
    r0 = solve_ac_electrothermal_2d([sig, ret], include_dielectric_loss=False, **common)
    r1 = solve_ac_electrothermal_2d(
        [sig, ret],
        include_dielectric_loss=True,
        v_rms_v=10.0,
        er=4.2,
        tan_delta=0.02,
        **common,
    )
    assert r0["converged"] and r1["converged"]
    assert r0["loss_projection"] == "nonuniform_overlap"
    assert r1["dielectric_loss_w_m"] > 0.0
    assert r1["total_loss_w_m"] > r0["total_loss_w_m"]
    assert r1["peak_temp_c"] > r0["peak_temp_c"]
    assert r1["thermal_balance_rel"] < 1e-6
    tf = r1["thermal_field"]
    assert tf is not None
    assert len(tf["temp_c_grid"]) == len(tf["x_edges_mm"]) - 1
    assert len(tf["temp_c_grid"][0]) == len(tf["z_edges_mm"]) - 1
    assert tf["peak_temp_c"] >= tf["min_temp_c"] >= 25.0


def test_board_trace_ac_thermal_demo_board():
    board = load_board(demo_board_path())
    routed = [n for n in sorted({t.net for t in board.traces if t.net}) if board.traces_on_net(n)]
    assert routed
    res = board_trace_ac_thermal_study(
        board,
        routed[0],
        frequency_hz=1.0e7,
        current_rms_a=1.0,
        ambient_c=25.0,
        cells_per_skin=3.0,
        include_thermal_field=True,
    )
    assert res["converged"] is True
    assert res["peak_temp_c"] >= 25.0
    assert res["thermal_balance_rel"] < 1e-6
    assert res["loss_projection"] == "nonuniform_overlap"
    assert "thermal_field" in res
