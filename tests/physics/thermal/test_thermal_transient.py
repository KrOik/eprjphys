"""Analytical benchmarks and kernel invariants for transient 2.5D thermal simulation."""

from __future__ import annotations

import math

import numpy as np
import pytest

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

