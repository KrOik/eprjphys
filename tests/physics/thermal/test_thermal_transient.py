"""Analytical benchmarks and kernel invariants for transient 2.5D thermal simulation."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.solvers.thermal_3d_voxel import (
    RHO_CP_ALUMINUM_J_PER_M3K,
    SolidHeatPatch,
    ThermalSolid3DSpec,
)

from eprjphys.core.ir import ThermalEdgeClamp
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    build_piecewise_uniform_time_grid,
    estimate_junction_capacitance_j_per_k,
    evaluate_power_waveform,
    solve_transient_thermal_25d,
)


def test_1d_lumped_rc_heating_and_cooling_analytical_solution() -> None:
    """Single-cell lumped RC heating & cooling matches T_amb + P*R*(1 - exp(-t/(R*C))) within 1%."""
    # Single cell 10 mm x 10 mm x 1.0 mm, zero copper, constant convection h on top & bottom,
    # no radiation, no edge convection -> exact 1-node lumped RC system!
    xs = np.array([5.0], dtype=np.float64)
    ys = np.array([5.0], dtype=np.float64)
    dx_mm = 10.0
    dy_mm = 10.0
    area_m2 = (dx_mm * 1e-3) * (dy_mm * 1e-3)  # 1e-4 m^2
    thick_mm = 1.0
    rho_cp_fr4 = 1.6e6  # J/(m^3*K)
    h_conv = 25.0  # W/(m^2*K) on each face -> G = 2 * h * A

    t_cu_m = 35e-6
    k_fr4_z = 0.30
    c_th = rho_cp_fr4 * area_m2 * (thick_mm * 1e-3 + t_cu_m)  # J/K
    h_bot_eff = 1.0 / (1.0 / h_conv + (thick_mm * 1e-3) / k_fr4_z)
    g_th = (h_conv + h_bot_eff) * area_m2  # W/K
    r_th = 1.0 / g_th
    tau = r_th * c_th
    p_w = 0.25
    t_amb = 25.0

    mats = ThermalMaterialProps(
        k_fr4_z_w_per_mk=k_fr4_z,
        h_conv_top_w_per_m2k=h_conv,
        h_conv_bottom_w_per_m2k=h_conv,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )
    layers = [ThermalLayerSpec("TopLayer", t_cu_m, 0.0, z_mm=0.0)]
    hs = [HeatSourceSpec("R1", "TopLayer", (5.0, 5.0, 10.0, 10.0), power_w=p_w)]

    # Refined dt (200 steps over 2*tau) so Backward Euler discretization error is < 1%.
    duration_s = 2.0 * tau
    tr_heat = solve_transient_thermal_25d(
        layers,
        xs,
        ys,
        dx_mm,
        dy_mm,
        duration_s=duration_s,
        n_steps=200,
        time_grid_mode="uniform",
        heat_sources=hs,
        ambient_temp_c=t_amb,
        materials=mats,
        default_board_thickness_mm=thick_mm,
        rho_cp_fr4_j_per_m3k=rho_cp_fr4,
    )
    assert tr_heat.total_heat_capacity_j_per_k == pytest.approx(c_th, rel=1e-6)
    expected_rise = p_w * r_th * (1.0 - np.exp(-tr_heat.times_s / tau))
    actual_rise = tr_heat.peak_temp_rise_c
    # Compare across t > 0.1 * tau where rise is non-trivial
    mask = tr_heat.times_s >= 0.1 * tau
    rel_err_heat = np.max(np.abs(actual_rise[mask] - expected_rise[mask]) / expected_rise[mask])
    assert rel_err_heat < 0.01

    # Cooling from t0 = t_amb + P*R with power_scale = 0.0
    t0 = t_amb + p_w * r_th
    tr_cool = solve_transient_thermal_25d(
        layers,
        xs,
        ys,
        dx_mm,
        dy_mm,
        duration_s=duration_s,
        n_steps=200,
        time_grid_mode="uniform",
        heat_sources=hs,
        power_scale=0.0,
        initial_temp_c=t0,
        ambient_temp_c=t_amb,
        materials=mats,
        default_board_thickness_mm=thick_mm,
        rho_cp_fr4_j_per_m3k=rho_cp_fr4,
    )
    expected_cool_rise = (t0 - t_amb) * np.exp(-tr_cool.times_s / tau)
    actual_cool_rise = tr_cool.peak_temp_rise_c
    rel_err_cool = np.max(np.abs(actual_cool_rise - expected_cool_rise) / (t0 - t_amb))
    assert rel_err_cool < 0.01


def test_1d_semi_infinite_slab_constant_flux_step_response() -> None:
    """Early-time surface rise matches 2 * q'' * sqrt(t / (pi * k * rho * c_p)) before reflection."""
    # 1D rod along X: nx=80 cells of dx=0.5 mm (L=40 mm), ny=1 cell of dy=1.0 mm, thickness=1.0 mm
    # Pure copper layer (k=385 W/(m*K), rho*cp=3.45e6 J/(m^3*K)), adiabatic faces (h_conv ~ 1e-6).
    nx = 80
    dx_mm = 0.5
    dy_mm = 1.0
    t_cu_m = 1.0e-3  # 1 mm thick copper slab
    xs = (np.arange(nx, dtype=np.float64) + 0.5) * dx_mm
    ys = np.array([0.5 * dy_mm], dtype=np.float64)

    k_cu = 385.0
    rho_cp_cu = 3.45e6

    # Inject heat Q at cell 0 (left end, x in [0, dx]); cross-sectional area A_cs = dy * t_cu
    q_w = 0.5
    area_cs_m2 = (dy_mm * 1e-3) * t_cu_m
    q_flux = q_w / area_cs_m2  # W/m^2

    mats = ThermalMaterialProps(
        k_cu_w_per_mk=k_cu,
        k_fr4_xy_w_per_mk=1.0e-6,
        k_fr4_z_w_per_mk=1.0e-6,
        h_conv_top_w_per_m2k=1.0e-6,
        h_conv_bottom_w_per_m2k=1.0e-6,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )
    layers = [ThermalLayerSpec("TopLayer", t_cu_m, 1.0, z_mm=0.0)]
    hs = [HeatSourceSpec("H0", "TopLayer", (0.25, 0.5, 0.5, 1.0), power_w=q_w)]

    # Diffusion time to far boundary L=40 mm is L^2 / (4*alpha) ~ 3.6 s.
    # Evaluate over t in [0.15, 0.60] s (well past 1-cell transient dx^2/alpha ~ 2.2 ms,
    # well before far-end reflection).
    tr = solve_transient_thermal_25d(
        layers,
        xs,
        ys,
        dx_mm,
        dy_mm,
        duration_s=0.6,
        n_steps=120,
        time_grid_mode="uniform",
        heat_sources=hs,
        ambient_temp_c=25.0,
        materials=mats,
        default_board_thickness_mm=1.0,
        rho_cp_cu_j_per_m3k=rho_cp_cu,
        rho_cp_fr4_j_per_m3k=1.0,  # negligible FR4 volume since copper fills slab
    )
    # Check surface (cell 0) temperature rise vs analytical 2 * q'' * sqrt(t / (pi * k * rho * cp))
    mask = (tr.times_s >= 0.15) & (tr.times_s <= 0.60)
    t_eval = tr.times_s[mask]
    dt_analytical = 2.0 * q_flux * np.sqrt(t_eval / (math.pi * k_cu * rho_cp_cu))
    dt_numeric = tr.peak_temp_rise_c[mask]
    rel_err = np.max(np.abs(dt_numeric - dt_analytical) / dt_analytical)
    assert rel_err < 0.08, f"Semi-infinite slab relative error too high: {rel_err:.4f}"


def test_per_device_waveforms_energy_conservation_and_preconditioner_reuse() -> None:
    """Independent per-device waveforms conserve energy on every step and reuse preconditioners."""
    xs = np.arange(12, dtype=np.float64) + 0.5
    ys = np.arange(10, dtype=np.float64) + 0.5
    layers = [ThermalLayerSpec("TopLayer", 35e-6, 0.4)]
    hs = [
        HeatSourceSpec(
            "U1",
            "TopLayer",
            (3.0, 5.0, 3.0, 3.0),
            power_w=1.5,
            theta_jb_c_per_w=10.0,
            theta_jc_c_per_w=8.0,
            tj_max_c=80.0,
            package_family="QFN",
        ),
        HeatSourceSpec(
            "U2",
            "TopLayer",
            (9.0, 5.0, 3.0, 3.0),
            power_w=0.8,
            theta_jb_c_per_w=15.0,
            theta_jc_c_per_w=12.0,
            tj_max_c=105.0,
            package_family="SOIC",
        ),
    ]
    mats = ThermalMaterialProps(include_radiation=True)
    model = CachedThermalModel.from_specs(layers, xs, ys, 1.0, 1.0, heat_sources=hs, materials=mats)

    waveforms = {
        "U1": {"type": "pulse", "t_start_s": 0.0, "pulse_width_s": 0.05, "on_scale": 2.0, "off_scale": 0.1},
        "U2": {"type": "step", "t_on_s": 0.5, "on_scale": 1.0, "off_scale": 0.0},
    }
    tr = model.solve_transient(
        duration_s=10.0,
        time_grid_mode="piecewise_uniform",
        device_waveforms=waveforms,
        rad_tol_c=1.0e-4,
        rad_max_iter=15,
        record_snapshots=True,
        max_snapshots=8,
    )

    # Exact waveform breakpoints (0.05 and 0.5) must be present in times_s.
    assert np.any(np.isclose(tr.times_s, 0.05, atol=1e-9))
    assert np.any(np.isclose(tr.times_s, 0.5, atol=1e-9))

    # Independent power trajectories: U1 high during (0, 0.05], U2 zero until > 0.5.
    idx_pulse = int(np.argmin(np.abs(tr.times_s - 0.05)))
    idx_after_step = int(np.searchsorted(tr.times_s, 0.5, side="right"))
    assert tr.device_powers_w["U1"][idx_pulse] == pytest.approx(3.0)
    assert tr.device_powers_w["U2"][idx_pulse] == pytest.approx(0.0)
    assert tr.device_powers_w["U1"][idx_after_step] == pytest.approx(0.15)
    assert tr.device_powers_w["U2"][idx_after_step] == pytest.approx(0.8)

    # Energy conservation on EVERY step: heat_balance_error_w <= max(1e-7, 1e-4 * total_power_w)
    assert np.all(tr.boundary_converged)
    for k in range(1, len(tr.times_s)):
        tol_k = max(1.0e-7, 1.0e-4 * float(tr.total_power_w[k]))
        assert tr.heat_balance_error_w[k] <= tol_k, (
            f"Step {k} (t={tr.times_s[k]}s): err={tr.heat_balance_error_w[k]} > tol={tol_k}"
        )

    # Multi-decade piecewise-uniform segments must reuse preconditioners across steps in each segment.
    n_steps = len(tr.times_s) - 1
    assert n_steps >= 20
    assert tr.preconditioner_builds < n_steps // 2

    # Snapshots bounded by max_snapshots
    assert len(tr.snapshots) <= 8
    assert len(tr.snapshot_times_s) == len(tr.snapshots)


def test_waveform_evaluator_all_types() -> None:
    """Verify constant, step, pulse, duty_cycle, cooldown, and piecewise_linear waveform shapes."""
    assert evaluate_power_waveform({"type": "constant", "scale": 1.5}, 2.0) == pytest.approx(1.5)
    assert evaluate_power_waveform({"type": "step", "t_on_s": 0.5, "on_scale": 2.0}, 0.5) == pytest.approx(0.0)
    assert evaluate_power_waveform({"type": "step", "t_on_s": 0.5, "on_scale": 2.0}, 0.51) == pytest.approx(2.0)
    pulse_wf = {"type": "pulse", "t_start_s": 0.0, "pulse_width_s": 0.05}
    assert evaluate_power_waveform(pulse_wf, 0.05) == pytest.approx(1.0)
    assert evaluate_power_waveform(pulse_wf, 0.051) == pytest.approx(0.0)
    assert evaluate_power_waveform({"type": "duty_cycle", "period_s": 1.0, "duty": 0.2}, 0.15) == pytest.approx(1.0)
    assert evaluate_power_waveform({"type": "duty_cycle", "period_s": 1.0, "duty": 0.2}, 0.5) == pytest.approx(0.0)
    assert evaluate_power_waveform({"type": "cooldown", "t_off_s": 0.0}, 0.0) == pytest.approx(1.0)
    assert evaluate_power_waveform({"type": "cooldown", "t_off_s": 0.0}, 0.01) == pytest.approx(0.0)
    pwl = {"type": "piecewise_linear", "points": [[0.0, 0.0], [1.0, 2.0], [2.0, 1.0]]}
    assert evaluate_power_waveform(pwl, 0.5) == pytest.approx(1.0)
    assert evaluate_power_waveform(pwl, 1.5) == pytest.approx(1.5)


def test_default_junction_capacitance_priors_vs_zero_algebraic_node() -> None:
    """Default package C_j eliminates instantaneous Tj jump at t_1; explicit 0.0 J/K stays algebraic."""
    xs = np.arange(8, dtype=np.float64) + 0.5
    ys = np.arange(8, dtype=np.float64) + 0.5
    layers = [ThermalLayerSpec("TopLayer", 35e-6, 0.5)]
    hs = [
        HeatSourceSpec(
            "U1",
            "TopLayer",
            (4.0, 4.0, 3.0, 3.0),
            power_w=2.0,
            theta_jb_c_per_w=20.0,
            theta_jc_c_per_w=10.0,
            tj_max_c=60.0,
            package_family="DPAK",
        )
    ]
    model = CachedThermalModel.from_specs(layers, xs, ys, 1.0, 1.0, heat_sources=hs)

    # Prior capacitance should be positive and scale by package family.
    c_dpak = estimate_junction_capacitance_j_per_k("DPAK", 36e-6)
    c_sot23 = estimate_junction_capacitance_j_per_k("SOT-23", 6e-6)
    assert c_dpak > c_sot23 > 0.0

    # With default junction capacitance prior, short dt=1ms has smooth rise (no instant 40 C jump).
    tr_default = model.solve_transient(
        duration_s=0.01,
        n_steps=10,
        time_grid_mode="uniform",
        use_default_junction_capacitance=True,
    )
    # With explicit 0.0 J/K (algebraic DAE index-1), Tj jumps immediately by ~P * theta_jb at t_1.
    tr_zero = model.solve_transient(
        duration_s=0.01,
        n_steps=10,
        time_grid_mode="uniform",
        junction_capacitance_j_per_k=0.0,
    )
    tj1_default = float(tr_default.device_junction_temps_c["U1"][1])
    tj1_zero = float(tr_zero.device_junction_temps_c["U1"][1])
    assert tj1_zero - 25.0 > 20.0  # immediate algebraic jump
    assert tj1_default < tj1_zero - 10.0  # thermal mass damps instantaneous jump

    # Time-to-limit t_reach_tj_max_s is computed when Tj crosses tj_max_c=60 C.
    assert tr_zero.device_t_reach_tj_max_s["U1"] is not None
    assert 0.0 <= tr_zero.device_t_reach_tj_max_s["U1"] <= 0.01


def test_piecewise_uniform_time_grid_structure() -> None:
    """Piecewise-uniform grid inserts breakpoints and preserves uniform dt within each segment."""
    t = build_piecewise_uniform_time_grid(
        100.0,
        time_grid_mode="piecewise_uniform",
        breakpoints_s=[0.05, 0.5],
        steps_per_decade=10,
    )
    assert t[0] == 0.0
    assert t[-1] == pytest.approx(100.0)
    assert np.all(np.diff(t) > 0.0)
    assert np.any(np.isclose(t, 0.05, atol=1e-12))
    assert np.any(np.isclose(t, 0.5, atol=1e-12))
    # Count distinct dt buckets (tolerance 1e-6) - should be far fewer than len(t)-1
    dts = np.diff(t)
    unique_segments = 1 + int(np.sum(~np.isclose(dts[1:], dts[:-1], rtol=0.01)))
    assert unique_segments <= 6


def _make_closed_box_solid3d(
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
    *,
    name: str = "box",
    solid_id: int = 0,
):
    from eprjphys.solvers.collision_3d import Solid3D, _signed_tetrahedral_volume, check_solid_manifold

    verts = np.array(
        [
            [x0, y0, z0],
            [x1, y0, z0],
            [x1, y1, z0],
            [x0, y1, z0],
            [x0, y0, z1],
            [x1, y0, z1],
            [x1, y1, z1],
            [x0, y1, z1],
        ],
        dtype=np.float64,
    )
    faces = np.array(
        [
            (0, 2, 1), (0, 3, 2),
            (0, 1, 5), (0, 5, 4),
            (1, 2, 6), (1, 6, 5),
            (2, 3, 7), (2, 7, 6),
            (3, 0, 4), (3, 4, 7),
            (4, 5, 6), (4, 6, 7),
        ],
        dtype=np.int64,
    )
    is_mf, _, _ = check_solid_manifold(verts, faces)
    return Solid3D(
        solid_id=solid_id,
        vertices=verts,
        faces=faces,
        aabb_min=(x0, y0, z0),
        aabb_max=(x1, y1, z1),
        xy_area_mm2=(x1 - x0) * (y1 - y0),
        signed_volume_mm3=_signed_tetrahedral_volume(verts, faces),
        name=name,
        is_manifold=is_mf,
    )


def test_3d_solid_patch_and_voxel_device_waveforms_power_and_margins() -> None:
    """Transient waveforms & device_power_scale work with solids_3d patches and voxel_network devices."""
    from eprjphys.solvers.thermal_3d_mesh_voxel import Solid3DThermalSpec, SolidMaterialProps
    from eprjphys.solvers.thermal_3d_voxel import (
        RHO_CP_ALUMINUM_J_PER_M3K,
        SolidHeatPatch,
        ThermalSolid3DSpec,
    )

    xs = np.arange(10, dtype=np.float64) * 2.0 + 1.0
    ys = np.arange(10, dtype=np.float64) * 2.0 + 1.0
    layers = [ThermalLayerSpec("TopLayer", 35e-6, 0.5, z_mm=0.0)]
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=15.0,
        h_conv_bottom_w_per_m2k=15.0,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )
    hs = [
        HeatSourceSpec(
            "U1",
            "TopLayer",
            (4.0, 4.0, 4.0, 4.0),
            power_w=0.5,
            theta_jb_c_per_w=10.0,
            theta_jc_c_per_w=10.0,
            tj_max_c=100.0,
        )
    ]
    patch_solid = ThermalSolid3DSpec(
        name="patch_blk",
        box_mm=(12.0, 2.0, 0.0, 18.0, 8.0, 2.0),
        k_w_per_mk=150.0,
        rho_cp_j_per_m3k=RHO_CP_ALUMINUM_J_PER_M3K,
        heat_patches=(
            SolidHeatPatch(
                name="p1",
                power_w=0.4,
                box_mm=(13.0, 3.0, 1.5, 17.0, 7.0, 2.0),
                face="z_max",
            ),
        ),
        voxel_size_mm=(2.0, 2.0, 1.0),
    )
    box_v1 = _make_closed_box_solid3d(2.0, 12.0, 0.0, 8.0, 18.0, 2.0, name="v1_body", solid_id=1)
    box_v2 = _make_closed_box_solid3d(12.0, 12.0, 0.0, 18.0, 18.0, 2.0, name="v2_body", solid_id=2)
    mat_v = SolidMaterialProps("mold", k_w_per_mk=2.0, rho_cp_j_per_m3k=1.0e6)
    spec_v1 = Solid3DThermalSpec(
        solids=(box_v1,),
        refdes="V1",
        power_w=2.0,
        tj_max_c=40.0,
        material_overrides={"v1_body": mat_v},
        target_voxel_mm=2.0,
    )
    spec_v2 = Solid3DThermalSpec(
        solids=(box_v2,),
        refdes="V2",
        power_w=1.0,
        tj_max_c=None,
        material_overrides={"v2_body": mat_v},
        target_voxel_mm=2.0,
    )

    model = CachedThermalModel.from_specs(
        layers,
        xs,
        ys,
        2.0,
        2.0,
        heat_sources=hs,
        materials=mats,
        solids_3d=(patch_solid,),
        solid_3d_specs=(spec_v1, spec_v2),
    )

    waveforms = {
        "V1": {"type": "step", "t_on_s": 0.2, "on_scale": 2.5, "off_scale": 0.0},
    }
    tr = model.solve_transient(
        duration_s=1.0,
        n_steps=10,
        time_grid_mode="uniform",
        power_scale=0.5,
        device_waveforms=waveforms,
        device_power_scale={"V2": 0.2},
    )

    assert np.all(tr.boundary_converged)
    # At t=0.1s (step 1): U1=0.25W, V1=0.0W, V2=0.1W, patch=0.2W -> total=0.55W
    assert tr.device_powers_w["U1"][1] == pytest.approx(0.25)
    assert tr.device_powers_w["V1"][1] == pytest.approx(0.0)
    assert tr.device_powers_w["V2"][1] == pytest.approx(0.1)
    assert tr.total_power_w[1] == pytest.approx(0.55)

    # At t=1.0s (final step): U1=0.25W, V1=2.0*0.5*2.5=2.5W, V2=0.1W, patch=0.2W -> total=3.05W
    assert tr.device_powers_w["V1"][-1] == pytest.approx(2.5)
    assert tr.device_powers_w["V2"][-1] == pytest.approx(0.1)
    assert tr.total_power_w[-1] == pytest.approx(3.05)
    assert tr.final_result.solid_results["patch_blk"].power_in_w == pytest.approx(0.2)
    v1_dev_res = next(d for d in tr.final_result.device_results if d.refdes == "V1")
    assert v1_dev_res.power_w == pytest.approx(2.5)

    # Energy balance on every step
    for k in range(1, len(tr.times_s)):
        tol_k = max(1.0e-7, 1.0e-4 * float(tr.total_power_w[k]))
        assert tr.heat_balance_error_w[k] <= tol_k

    # Margin tracking for voxel_network devices (with and without tj_max_c)
    assert "V1" in tr.device_worst_margin_c
    assert tr.device_worst_margin_c["V1"] == pytest.approx(
        40.0 - tr.device_peak_junction_temp_c["V1"]
    )
    assert tr.device_peak_junction_temp_c["V1"] > 40.0
    assert tr.device_t_reach_tj_max_s["V1"] is not None
    assert 0.2 <= tr.device_t_reach_tj_max_s["V1"] <= 1.0
    assert tr.device_worst_margin_c["V2"] is None
    assert tr.device_t_reach_tj_max_s["V2"] is None


def test_default_junction_capacitance_precedence_matches_mapping_branch() -> None:
    """junction_capacitance_j_per_k=None honors package_capacitance_j_per_k and solid_attached."""
    from eprjphys.solvers.thermal_3d_voxel import (
        RHO_CP_ALUMINUM_J_PER_M3K,
        ThermalSolid3DSpec,
    )
    from eprjphys.solvers.thermal_25d import RHO_CP_PACKAGE_J_PER_M3K

    xs = np.arange(10, dtype=np.float64) * 2.0 + 1.0
    ys = np.arange(10, dtype=np.float64) * 2.0 + 1.0
    layers = [ThermalLayerSpec("TopLayer", 35e-6, 0.5, z_mm=0.0)]
    hs = [
        HeatSourceSpec(
            "U_EXP",
            "TopLayer",
            (4.0, 4.0, 4.0, 4.0),
            power_w=1.0,
            theta_jb_c_per_w=10.0,
            theta_jc_c_per_w=5.0,
            package_capacitance_j_per_k=0.123,
        ),
        HeatSourceSpec(
            "U_ATT",
            "TopLayer",
            (14.0, 4.0, 4.0, 4.0),
            power_w=1.0,
            theta_jb_c_per_w=10.0,
            theta_jc_c_per_w=5.0,
        ),
        HeatSourceSpec(
            "U_DEF",
            "TopLayer",
            (10.0, 14.0, 4.0, 4.0),
            power_w=1.0,
            theta_jb_c_per_w=10.0,
            theta_jc_c_per_w=5.0,
            package_family="QFN",
        ),
    ]
    hs_solid = ThermalSolid3DSpec(
        name="hs_att",
        box_mm=(12.0, 2.0, 0.0, 16.0, 6.0, 4.0),
        k_w_per_mk=200.0,
        rho_cp_j_per_m3k=RHO_CP_ALUMINUM_J_PER_M3K,
        attach_junctions=("U_ATT",),
        voxel_size_mm=(2.0, 2.0, 2.0),
    )
    model = CachedThermalModel.from_specs(
        layers, xs, ys, 2.0, 2.0, heat_sources=hs, solids_3d=(hs_solid,)
    )

    for use_default in (True, False):
        cap_none = model._build_node_heat_capacity_j_per_k(
            junction_capacitance_j_per_k=None,
            use_default_junction_capacitance=use_default,
        )
        cap_map = model._build_node_heat_capacity_j_per_k(
            junction_capacitance_j_per_k={},
            use_default_junction_capacitance=use_default,
        )
        np.testing.assert_allclose(cap_none, cap_map, rtol=1e-12, atol=1e-15)

        by_ref = {j.refdes: j for j in model.junction_specs}
        assert cap_none[by_ref["U_EXP"].node_idx] == pytest.approx(0.123)
        j_att = by_ref["U_ATT"]
        assert j_att.solid_attached
        pkg_h_m = min(1.5e-3, 0.35 * math.sqrt(max(j_att.body_area_m2, 1.0e-6)))
        expected_att = RHO_CP_PACKAGE_J_PER_M3K * j_att.body_area_m2 * pkg_h_m
        assert cap_none[j_att.node_idx] == pytest.approx(expected_att)


def test_array_initial_temp_initializes_solids_3d_and_voxel_network() -> None:
    """Array initial_temp_c initializes both solids_3d and voxel_network voxels to grid mean."""
    from eprjphys.solvers.thermal_3d_mesh_voxel import Solid3DThermalSpec, SolidMaterialProps
    from eprjphys.solvers.thermal_3d_voxel import (
        RHO_CP_ALUMINUM_J_PER_M3K,
        ThermalSolid3DSpec,
    )

    xs = np.arange(8, dtype=np.float64) * 2.0 + 1.0
    ys = np.arange(8, dtype=np.float64) * 2.0 + 1.0
    layers = [ThermalLayerSpec("TopLayer", 35e-6, 0.5, z_mm=0.0)]
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=10.0,
        h_conv_bottom_w_per_m2k=10.0,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )
    solid_blk = ThermalSolid3DSpec(
        name="blk",
        box_mm=(2.0, 2.0, 0.0, 6.0, 6.0, 2.0),
        k_w_per_mk=200.0,
        rho_cp_j_per_m3k=RHO_CP_ALUMINUM_J_PER_M3K,
        voxel_size_mm=(2.0, 2.0, 2.0),
    )
    box_v1 = _make_closed_box_solid3d(10.0, 10.0, 0.0, 14.0, 14.0, 2.0, name="v1_box", solid_id=1)
    spec_v1 = Solid3DThermalSpec(
        solids=(box_v1,),
        refdes="V1",
        power_w=0.0,
        is_powered=True,
        material_overrides={"v1_box": SolidMaterialProps("al", k_w_per_mk=200.0, rho_cp_j_per_m3k=2.4e6)},
        target_voxel_mm=2.0,
    )
    model = CachedThermalModel.from_specs(
        layers,
        xs,
        ys,
        2.0,
        2.0,
        ambient_temp_c=25.0,
        materials=mats,
        solids_3d=(solid_blk,),
        solid_3d_specs=(spec_v1,),
    )

    t0_arr = np.full((1, 8, 8), 85.0, dtype=np.float64)
    tr = model.solve_transient(
        duration_s=0.1,
        n_steps=2,
        time_grid_mode="uniform",
        power_scale=0.0,
        initial_temp_c=t0_arr,
    )
    assert tr.solid_peak_temps_c["blk"][0] == pytest.approx(85.0)
    assert tr.device_junction_temps_c["V1"][0] == pytest.approx(85.0)
    # Cooldown from 85 C should remain well above 25 C over 0.1 s
    assert tr.solid_peak_temps_c["blk"][-1] > 80.0
    assert tr.device_junction_temps_c["V1"][-1] > 80.0


def test_transient_solids_3d_heat_patches_with_device_waveforms_power_accounting() -> None:
    """Case A: solids_3d heat_patches + device_waveforms avoids UnboundLocalError and conserves energy."""
    dx_mm = 4.0
    xs = np.arange(2.0, 16.0, dx_mm, dtype=np.float64)
    ys = np.arange(2.0, 16.0, dx_mm, dtype=np.float64)
    layers = [ThermalLayerSpec("TopLayer", 35e-6, 0.5, z_mm=0.0)]
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=15.0,
        h_conv_bottom_w_per_m2k=15.0,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )
    hs = [HeatSourceSpec("U1", "TopLayer", (8.0, 8.0, 4.0, 4.0), power_w=1.5)]
    patch_power_w = 3.0
    solid_spec = ThermalSolid3DSpec(
        name="heatsink_slab",
        box_mm=(0.0, 0.0, 0.0, 16.0, 16.0, 4.0),
        k_w_per_mk=200.0,
        rho_cp_j_per_m3k=RHO_CP_ALUMINUM_J_PER_M3K,
        adiabatic_faces=frozenset({"x_min", "x_max", "y_min", "y_max", "z_min"}),
        fixed_temp_faces={"z_max": 25.0},
        heat_patches=(
            SolidHeatPatch(
                name="patch_src",
                power_w=patch_power_w,
                box_mm=(4.0, 4.0, 0.0, 12.0, 12.0, 1.0),
                face="z_min",
            ),
        ),
        voxel_size_mm=(4.0, 4.0, 2.0),
    )
    model = CachedThermalModel.from_specs(
        layers,
        xs,
        ys,
        dx_mm,
        dx_mm,
        heat_sources=hs,
        ambient_temp_c=25.0,
        materials=mats,
        solids_3d=(solid_spec,),
    )
    global_scale = 0.5
    tr = model.solve_transient(
        duration_s=1.0,
        n_steps=5,
        time_grid_mode="uniform",
        power_scale=global_scale,
        device_waveforms={"U1": {"type": "step", "t_on_s": 0.2, "on_scale": 2.0}},
        record_snapshots=True,
    )
    expected_patch_w = patch_power_w * global_scale  # 1.5 W
    # At t=0: step waveform for U1 is off (0.0 W), solid patch is active (1.5 W).
    assert tr.device_powers_w["U1"][0] == pytest.approx(0.0, abs=1e-12)
    assert tr.total_power_w[0] == pytest.approx(expected_patch_w, rel=1e-9)

    assert len(tr.snapshots) == 5
    for k, snap in enumerate(tr.snapshots, start=1):
        t_k = float(tr.times_s[k])
        expected_u1_w = 0.0 if t_k <= 0.2 + 1e-12 else 1.5 * global_scale * 2.0
        expected_total_w = expected_u1_w + expected_patch_w

        assert snap.solid_results["heatsink_slab"].power_in_w == pytest.approx(
            expected_patch_w, rel=1e-9
        )
        assert tr.device_powers_w["U1"][k] == pytest.approx(expected_u1_w, rel=1e-9)
        assert tr.total_power_w[k] == pytest.approx(expected_total_w, rel=1e-9)
        assert snap.total_power_w == pytest.approx(expected_total_w, rel=1e-9)
        tol_k = max(1.0e-7, 1.0e-4 * float(tr.total_power_w[k]))
        assert tr.heat_balance_error_w[k] <= tol_k, (
            f"Step {k} (t={t_k}s): err={tr.heat_balance_error_w[k]} > tol={tol_k}"
        )


def test_solve_transient_per_step_copper_resistivity_scaling_and_guardrails() -> None:
    """solve_transient scales copper Joule power with local T(t), clamps cold extremes, and rejects NaN."""
    from eprjphys.core.units import CU_ALPHA_20C

    xs = np.array([5.0], dtype=np.float64)
    ys = np.array([5.0], dtype=np.float64)
    dx_mm = 10.0
    dy_mm = 10.0
    t_amb = 25.0
    # Choose h_conv and Joule power so steady rise is ~+80 C (from 25 C to ~105 C).
    h_conv = 25.0
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=h_conv,
        h_conv_bottom_w_per_m2k=h_conv,
        include_radiation=False,
        use_temp_dependent_convection=False,
    )
    layers = [ThermalLayerSpec("TopLayer", 35e-6, 1.0, z_mm=0.0)]
    model = CachedThermalModel.from_specs(
        layers,
        xs,
        ys,
        dx_mm,
        dy_mm,
        ambient_temp_c=t_amb,
        materials=mats,
        default_board_thickness_mm=1.0,
    )
    # Effective conductance is ~0.00485 W/K; 0.30 W base Joule with resistivity feedback reaches ~+80 C.
    base_joule_w = 0.30
    joule_map = np.array([[[base_joule_w]]], dtype=np.float64)

    tr_scaled = model.solve_transient(
        duration_s=120.0,
        n_steps=40,
        time_grid_mode="uniform",
        joule_power_map_w=joule_map,
        joule_ref_temp_c=t_amb,
        initial_temp_c=t_amb,
    )
    tr_fixed = model.solve_transient(
        duration_s=120.0,
        n_steps=40,
        time_grid_mode="uniform",
        joule_power_map_w=joule_map,
        joule_ref_temp_c=None,
        initial_temp_c=t_amb,
    )

    # At t = 0, T = T_ref so initial Joule power is identical.
    assert tr_scaled.total_power_w[0] == pytest.approx(base_joule_w, rel=1e-6)
    assert tr_fixed.total_power_w[0] == pytest.approx(base_joule_w, rel=1e-6)

    # Peak temperature rise with resistivity scaling exceeds fixed-resistivity run,
    # and the final-step copper Joule power matches base_joule_w * (1 + alpha * (T_prev - T_ref)).
    assert tr_scaled.peak_temp_c[-1] > tr_fixed.peak_temp_c[-1] + 10.0
    dt_prev = float(tr_scaled.peak_temp_c[-2] - t_amb)
    assert dt_prev > 60.0
    expected_ratio = 1.0 + CU_ALPHA_20C * dt_prev
    actual_ratio = float(tr_scaled.total_power_w[-1] / tr_scaled.total_power_w[0])
    assert actual_ratio == pytest.approx(expected_ratio, rel=1e-4)
    assert actual_ratio > 1.24

    # Preconditioner reuse is preserved on uniform dt (only 1 build for 40 steps).
    assert tr_scaled.preconditioner_builds <= 2

    # Lower-bound clamping to 0.1 when T_step << T_ref prevents negative Joule power.
    tr_clamped = model.solve_transient(
        duration_s=1.0,
        n_steps=4,
        time_grid_mode="uniform",
        joule_power_map_w=joule_map,
        joule_ref_temp_c=500.0,
        initial_temp_c=t_amb,
    )
    assert tr_clamped.total_power_w[0] == pytest.approx(0.1 * base_joule_w, rel=1e-6)
    assert np.all(tr_clamped.total_power_w >= 0.1 * base_joule_w - 1e-12)

    # Non-finite Joule maps are rejected even when joule_power_scale is 0.0.
    bad_map = np.array([[[float("nan")]]], dtype=np.float64)
    with pytest.raises(ValueError, match="finite"):
        model.solve_transient(
            duration_s=1.0,
            n_steps=2,
            joule_power_map_w=bad_map,
            joule_power_scale=0.0,
            joule_ref_temp_c=t_amb,
        )

    # Boolean / invalid resistivity parameters are rejected.
    with pytest.raises(ValueError, match="joule_temp_coeff_per_k"):
        model.solve_transient(
            duration_s=1.0,
            n_steps=2,
            joule_power_map_w=joule_map,
            joule_ref_temp_c=t_amb,
            joule_temp_coeff_per_k=True,  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="joule_ref_temp_c"):
        model.solve_transient(
            duration_s=1.0,
            n_steps=2,
            joule_power_map_w=joule_map,
            joule_ref_temp_c=True,  # type: ignore[arg-type]
        )

def _make_clamped_test_model(
    *,
    nx: int = 16,
    ny: int = 12,
    include_radiation: bool = True,
    edge_clamps: tuple[ThermalEdgeClamp, ...] | None = None,
) -> CachedThermalModel:
    xs = np.arange(nx, dtype=np.float64) + 0.5
    ys = np.arange(ny, dtype=np.float64) + 0.5
    layers = [
        ThermalLayerSpec("TopLayer", 35e-6, 0.4, z_mm=0.0),
        ThermalLayerSpec("BottomLayer", 35e-6, 0.6, z_mm=1.6),
    ]
    hs = [
        HeatSourceSpec(
            "U1",
            "TopLayer",
            (nx * 0.5, ny * 0.5, 3.0, 3.0),
            power_w=2.0,
            theta_jb_c_per_w=10.0,
            theta_jc_c_per_w=8.0,
            tj_max_c=95.0,
            package_family="QFN",
        ),
    ]
    clamps = (
        (
            ThermalEdgeClamp(
                start_mm=(0.0, 0.0),
                end_mm=(0.0, float(ny)),
                strip_width_mm=1.2,
                temperature_c=30.0,
            ),
        )
        if edge_clamps is None
        else edge_clamps
    )
    mats = ThermalMaterialProps(
        include_radiation=include_radiation,
        edge_clamps=clamps,
    )
    return CachedThermalModel.from_specs(layers, xs, ys, 1.0, 1.0, heat_sources=hs, materials=mats)


def test_pulsed_duty_cycle_clamped_reuses_two_preconditioner_buckets() -> None:
    """6-cycle duty_cycle waveform on a clamped board builds only 2 preconditioners (ON and OFF)."""
    model = _make_clamped_test_model()
    wf = {"type": "duty_cycle", "period_s": 1.0, "duty": 0.2, "on_scale": 1.0, "off_scale": 0.0}
    tr = model.solve_transient(
        duration_s=6.0,
        time_grid_mode="piecewise_uniform",
        device_waveforms={"U1": wf},
        rad_tol_c=1.0e-4,
        rad_max_iter=12,
        record_snapshots=True,
        max_snapshots=4,
    )
    assert tr.preconditioner_builds == 2
    assert np.all(tr.boundary_converged)
    for k in range(1, len(tr.times_s)):
        tol_k = max(1.0e-7, 1.0e-4 * max(float(tr.total_power_w[k]), 1.0))
        assert tr.heat_balance_error_w[k] <= tol_k
    assert tr.snapshots
    assert all(len(s.clamp_heat_w) == 1 and math.isfinite(s.clamp_heat_w[0]) for s in tr.snapshots)


def test_multirate_transient_lru_preconditioner_cache_and_eviction() -> None:
    """3- and 4-rate alternating step grids build <=1 preconditioner per bucket; 5-rate evicts LRU."""
    model = _make_clamped_test_model(nx=10, ny=8)

    def _build_times(dts: list[float], cycles: int) -> np.ndarray:
        seq = dts * cycles
        return np.concatenate(([0.0], np.cumsum(seq, dtype=np.float64)))

    t3 = _build_times([0.01, 0.1, 1.0], cycles=4)
    tr3 = model.solve_transient(time_points_s=t3, rad_tol_c=1.0e-4, rad_max_iter=10)
    assert tr3.preconditioner_builds == 3
    assert np.all(tr3.boundary_converged)

    t4 = _build_times([0.005, 0.05, 0.5, 5.0], cycles=3)
    tr4 = model.solve_transient(time_points_s=t4, rad_tol_c=1.0e-4, rad_max_iter=10)
    assert tr4.preconditioner_builds == 4
    assert np.all(tr4.boundary_converged)

    # 5 distinct step-size buckets exceed the default 4-entry LRU capacity and trigger eviction.
    t5 = _build_times([0.002, 0.02, 0.2, 2.0, 20.0], cycles=2)
    tr5 = model.solve_transient(time_points_s=t5, rad_tol_c=1.0e-4, rad_max_iter=10)
    assert tr5.preconditioner_builds > 5
    assert np.all(tr5.boundary_converged)


def test_transient_isolates_steady_state_preconditioners_and_rth_on_success_and_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """solve_transient preserves steady-state preconditioners and _last_converged_matrix, even on error."""
    model = _make_clamped_test_model(nx=10, ny=8)
    steady = model.solve_with_joule(rad_tol_c=1.0e-5, rad_max_iter=12)
    assert steady.boundary_converged
    saved_lu = model._lu_factor
    saved_mat = model._last_converged_matrix
    assert saved_lu is not None
    assert saved_mat is not None
    rth_before = model.compute_device_self_rth_c_per_w()
    assert "U1" in rth_before and rth_before["U1"] > 0.0

    t_alt = np.concatenate(([0.0], np.cumsum([0.02, 0.2, 0.02, 0.2])))
    model.solve_transient(time_points_s=t_alt, rad_tol_c=1.0e-4, rad_max_iter=10)
    assert model._lu_factor is saved_lu
    assert model._last_converged_matrix is saved_mat
    assert model.compute_device_self_rth_c_per_w() == pytest.approx(rth_before, rel=1e-12)

    orig_solve = model.solve_with_joule
    call_count = 0

    def _fail_second_step(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count >= 2:
            raise RuntimeError("simulated transient cancellation")
        return orig_solve(*args, **kwargs)

    monkeypatch.setattr(model, "solve_with_joule", _fail_second_step)
    with pytest.raises(RuntimeError, match="simulated transient cancellation"):
        model.solve_transient(time_points_s=t_alt, rad_tol_c=1.0e-4, rad_max_iter=10)
    assert model._lu_factor is saved_lu
    assert model._last_converged_matrix is saved_mat


def test_edge_clamp_lazy_cache_reduced_csr_hoisting_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lazy edge-clamp validation, cached CSR hoisting, transient mat_csr_solved skip, and fallback."""
    import eprjphys.solvers.thermal_25d as t25d

    # Invalid clamp must NOT raise during model construction (lazy validation on solve_with_joule).
    bad_clamp = (
        ThermalEdgeClamp(
            start_mm=(0.0, 0.0),
            end_mm=(0.0, 0.0),
            strip_width_mm=1.0,
            temperature_c=25.0,
        ),
    )
    bad_model = _make_clamped_test_model(nx=8, ny=8, edge_clamps=bad_clamp)
    with pytest.raises(ValueError, match="Invalid clamp dimensions"):
        bad_model.solve_with_joule()

    # Valid clamped model: np.meshgrid called only once across multiple solves.
    model = _make_clamped_test_model(nx=12, ny=10)
    meshgrid_calls = 0
    orig_meshgrid = np.meshgrid

    def _counting_meshgrid(*args, **kwargs):
        nonlocal meshgrid_calls
        meshgrid_calls += 1
        return orig_meshgrid(*args, **kwargs)

    monkeypatch.setattr(np, "meshgrid", _counting_meshgrid)
    steady_res = model.solve_with_joule(rad_tol_c=1.0e-5, rad_max_iter=12)
    assert meshgrid_calls == 1
    assert model._edge_clamp_cache_value is not None
    assert model._edge_clamp_cache_value[4] is not None  # reduced_csr_template cached

    # Transient solve reuses cached edge clamps AND skips mat_csr_solved (no diags() call).
    diags_calls = 0
    orig_diags = t25d.diags

    def _counting_diags(*args, **kwargs):
        nonlocal diags_calls
        diags_calls += 1
        return orig_diags(*args, **kwargs)

    monkeypatch.setattr(t25d, "diags", _counting_diags)
    cap_vec = model._build_node_heat_capacity_j_per_k()
    prev_dt = np.zeros(model.n_total, dtype=np.float64)
    tr_fast = model.solve_with_joule(
        rad_tol_c=1.0e-5,
        rad_max_iter=12,
        _cap_over_dt=cap_vec / 0.1,
        _prev_delta_t=prev_dt,
    )
    assert meshgrid_calls == 1
    assert diags_calls == 0

    # Fallback when len(self._csr_diag_slots) != self.n_total must match bit-for-bit within tolerance.
    fallback_model = _make_clamped_test_model(nx=12, ny=10)
    fallback_model._csr_diag_slots = np.zeros(0, dtype=np.int64)
    tr_fallback = fallback_model.solve_with_joule(
        rad_tol_c=1.0e-5,
        rad_max_iter=12,
        _cap_over_dt=cap_vec / 0.1,
        _prev_delta_t=prev_dt,
    )
    assert fallback_model._edge_clamp_cache_value is not None
    assert fallback_model._edge_clamp_cache_value[4] is None
    np.testing.assert_allclose(tr_fast.temperature_c, tr_fallback.temperature_c, atol=1e-9, rtol=1e-9)
    assert tr_fast.clamp_heat_w == pytest.approx(tr_fallback.clamp_heat_w, rel=1e-9, abs=1e-9)
    assert tr_fast.heat_balance_error_w == pytest.approx(
        tr_fallback.heat_balance_error_w, rel=1e-7, abs=1e-9
    )
    assert steady_res.clamp_heat_w

