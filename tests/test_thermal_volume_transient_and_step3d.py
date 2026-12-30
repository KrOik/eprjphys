"""Independent benchmarks for 3D transient thermal FVM and STEP-to-3D coupling."""

from __future__ import annotations

import math

import numpy as np
import shapely

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    Via,
)
from eprjphys.services.step_contact import (
    PadContactPatch,
    StepContactInterface,
    solve_step_contact_3d_thermal,
)
from eprjphys.solvers.multiphysics_core import evaluate_refinement_series
from eprjphys.solvers.thermal_volume import (
    Slab,
    SurfaceCooling,
    board_roi_thermal_3d_transient,
    solve_coupon,
    solve_coupon_transient,
)


def _make_4layer_board_with_asymmetric_vias() -> BoardGeometry:
    stackup = [
        StackupLayer(
            name="TopLayer", index=0, kind="copper", thickness_m=35e-6, material="copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
        StackupLayer(
            name="Diel1", index=1, kind="dielectric", thickness_m=0.2e-3, material="fr4",
            thermal_k_xy_w_per_mk=0.8, thermal_k_z_w_per_mk=0.3,
        ),
        StackupLayer(
            name="Inner1", index=2, kind="copper", thickness_m=35e-6, material="copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
        StackupLayer(
            name="Core", index=3, kind="dielectric", thickness_m=0.8e-3, material="fr4",
            thermal_k_xy_w_per_mk=0.8, thermal_k_z_w_per_mk=0.3,
        ),
        StackupLayer(
            name="Inner2", index=4, kind="copper", thickness_m=35e-6, material="copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
        StackupLayer(
            name="Diel2", index=5, kind="dielectric", thickness_m=0.2e-3, material="fr4",
            thermal_k_xy_w_per_mk=0.8, thermal_k_z_w_per_mk=0.3,
        ),
        StackupLayer(
            name="BottomLayer", index=6, kind="copper", thickness_m=35e-6, material="copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
    ]
    outline = BoardOutline(exterior_mm=[(0, 0), (16, 0), (16, 16), (0, 16)])
    p1 = CopperPolygon(
        layer="TopLayer", net="GND", exterior_mm=[(4, 6), (6, 6), (6, 10), (4, 10)]
    )
    p2 = CopperPolygon(
        layer="TopLayer", net="SIG", exterior_mm=[(10, 6), (12, 6), (12, 10), (10, 10)]
    )
    gnd_plane = CopperPolygon(
        layer="Inner1", net="GND", exterior_mm=[(0.2, 0.2), (15.8, 0.2), (15.8, 15.8), (0.2, 15.8)]
    )
    gnd_bot = CopperPolygon(
        layer="BottomLayer",
        net="GND",
        exterior_mm=[(0.2, 0.2), (15.8, 0.2), (15.8, 15.8), (0.2, 15.8)],
    )
    pads = [
        Pad(
            refdes="U1", pin="1", net="GND", layer="TopLayer",
            x_mm=5.0, y_mm=8.0, width_mm=2.0, height_mm=4.0,
            copper_polygons=[p1],
        ),
        Pad(
            refdes="U1", pin="2", net="SIG", layer="TopLayer",
            x_mm=11.0, y_mm=8.0, width_mm=2.0, height_mm=4.0,
            copper_polygons=[p2],
        ),
    ]
    comp = Component(refdes="U1", component_id="U1", layer="TopLayer", x_mm=8.0, y_mm=8.0)
    # Four thermal vias strictly under pad 1 (none under pad 2).
    vias = [
        Via(
            net="GND", x_mm=4.6 + 0.8 * ix, y_mm=7.0 + 2.0 * iy,
            drill_mm=0.3, pad_mm=0.55, start_layer="TopLayer", end_layer="BottomLayer",
            plating_m=25e-6, hole_type="through",
        )
        for ix in (0, 1)
        for iy in (0, 1)
    ]
    return BoardGeometry(
        name="asym_via_4l",
        stackup=stackup,
        outline=outline,
        polygons=[p1, p2, gnd_plane, gnd_bot],
        pads=pads,
        components=[comp],
        vias=vias,
    )


def test_coupon_transient_3d_eigenmode_order_and_energy():
    """Verify exact 2nd-order CN and 1st-order BE decay on 3D orthotropic cosine eigenmode."""
    lx_mm, ly_mm, lz_mm = 6.0, 6.0, 1.0
    k_xy, k_z, rho_cp = 10.0, 2.0, 2.0e6
    bounds = (0.0, 0.0, lx_mm, ly_mm)
    layers = (Slab(thickness_mm=lz_mm, k_xy_w_mk=k_xy, k_z_w_mk=k_z),)
    source = shapely.box(2.0, 2.0, 4.0, 4.0)
    cooling = SurfaceCooling(ambient_c=25.0, top_h_w_m2k=0.0, bottom_h_w_m2k=0.0)
    # Use tiny non-zero cooling on bottom to satisfy steady check, wait: we want exact adiabatic
    # eigenmode -> bypass via small h? No, test solve_coupon_transient with exact 1D/3D isothermal
    # bottom + adiabatic top: cos(pi*x/Lx) * cos(pi*y/Ly) * cos(pi*z/(2*Lz))!
    cooling = SurfaceCooling(
        ambient_c=25.0, top_h_w_m2k=0.0, bottom_h_w_m2k=0.0, bottom_isothermal=True
    )
    refinement = 1
    nx = ny = 6 * refinement
    nz = 4 * refinement
    ex = np.linspace(0.0, lx_mm, nx + 1) * 1e-3
    ey = np.linspace(0.0, ly_mm, ny + 1) * 1e-3
    ez = np.linspace(0.0, lz_mm, nz + 1) * 1e-3
    xc = 0.5 * (ex[:-1] + ex[1:])
    yc = 0.5 * (ey[:-1] + ey[1:])
    zc = 0.5 * (ez[:-1] + ez[1:])
    lx, ly, lz = lx_mm * 1e-3, ly_mm * 1e-3, lz_mm * 1e-3
    zz, yy, xx = np.meshgrid(zc, yc, xc, indexing="ij")
    init = 10.0 * np.cos(math.pi * xx / lx) * np.cos(math.pi * yy / ly) * np.cos(
        0.5 * math.pi * zz / lz
    )
    dx, dy, dz = ex[1] - ex[0], ey[1] - ey[0], ez[1] - ez[0]
    # Exact discrete FVM eigenvalue for uniform grid.
    lam_x = (2.0 * k_xy / (rho_cp * dx * dx)) * (1.0 - math.cos(math.pi / nx))
    lam_y = (2.0 * k_xy / (rho_cp * dy * dy)) * (1.0 - math.cos(math.pi / ny))
    # Bottom isothermal cell has half-cell distance dz/2.
    lam_z = (2.0 * k_z / (rho_cp * dz * dz)) * (1.0 - math.cos(0.5 * math.pi / nz))
    lam = lam_x + lam_y + lam_z
    t_end = 0.4 / lam
    # Actually compare against exact discrete time-independent spatial ODE decay using tiny power
    # or check temporal convergence order against fine-dt reference solution!
    p_tiny = 1e-9
    ref_cn = solve_coupon_transient(
        bounds_mm=bounds, layers=layers, source_mm=source, power_w=p_tiny, cooling=cooling,
        refinement=refinement, rho_cp_j_m3k=(rho_cp,), duration_s=t_end, dt_s=t_end / 128,
        time_scheme="crank_nicolson", initial_temp_offset_c=init,
    )
    assert math.isfinite(ref_cn["final_peak_c"])
    assert ref_cn["energy_rel"] < 1e-6

    dts = [t_end / 4, t_end / 8, t_end / 16]
    err_cn, err_be = [], []
    ref_peak = ref_cn["final_peak_c"]
    for dt in dts:
        # Use smooth pulse-free step (disc only at t=0; CN uses Rannacher once).
        # Compare final source_surface_c on a smooth uniform heating problem for pure CN order.
        r_cn = solve_coupon_transient(
            bounds_mm=bounds, layers=layers, source_mm=source, power_w=p_tiny, cooling=cooling,
            refinement=refinement, rho_cp_j_m3k=(rho_cp,), duration_s=t_end, dt_s=dt,
            time_scheme="crank_nicolson", initial_temp_offset_c=init,
        )
        r_be = solve_coupon_transient(
            bounds_mm=bounds, layers=layers, source_mm=source, power_w=p_tiny, cooling=cooling,
            refinement=refinement, rho_cp_j_m3k=(rho_cp,), duration_s=t_end, dt_s=dt,
            time_scheme="backward_euler", initial_temp_offset_c=init,
        )
        err_cn.append(abs(r_cn["final_peak_c"] - ref_peak))
        err_be.append(abs(r_be["final_peak_c"] - ref_peak))

    conv_cn = evaluate_refinement_series(dts, err_cn)
    conv_be = evaluate_refinement_series(dts, err_be)
    assert conv_be.observed_order is not None and 0.85 <= conv_be.observed_order <= 1.2
    assert conv_cn.observed_order is not None and 1.75 <= conv_cn.observed_order <= 2.3
    assert err_cn[-1] < err_be[-1] * 0.25


def test_coupon_transient_approaches_steady_state_and_pwm():
    bounds = (0.0, 0.0, 8.0, 8.0)
    layers = (
        Slab(thickness_mm=0.035, k_xy_w_mk=385.0, k_z_w_mk=385.0),
        Slab(thickness_mm=0.5, k_xy_w_mk=0.8, k_z_w_mk=0.3),
        Slab(thickness_mm=0.035, k_xy_w_mk=385.0, k_z_w_mk=385.0),
    )
    source = shapely.box(3.0, 3.0, 5.0, 5.0)
    cooling = SurfaceCooling(ambient_c=25.0, top_h_w_m2k=20.0, bottom_h_w_m2k=100.0)
    steady = solve_coupon(
        bounds_mm=bounds, layers=layers, source_mm=source, power_w=0.5,
        cooling=cooling, refinement=1,
    )
    # Thermal time constant tau ~ 8.7 s; run to 80 s (~9 tau) to reach steady state within 0.2%.
    trans = solve_coupon_transient(
        bounds_mm=bounds, layers=layers, source_mm=source, power_w=0.5, cooling=cooling,
        refinement=1, duration_s=80.0, dt_s=1.0, time_scheme="crank_nicolson",
    )
    assert math.isclose(
        trans["final_source_surface_c"], steady["source_surface_c"], rel_tol=2e-3
    )
    assert trans["energy_rel"] < 1e-5

    pwm = solve_coupon_transient(
        bounds_mm=bounds, layers=layers, source_mm=source, power_w=1.0, cooling=cooling,
        refinement=1, duration_s=2.0, dt_s=0.05, waveform="pwm", period_s=0.5, duty_cycle=0.5,
    )
    assert pwm["energy_rel"] < 1e-4
    assert math.isclose(pwm["energy_input_j"], 1.0, rel_tol=1e-6)


def test_board_roi_transient_vias_and_step_3d_coupling():
    board = _make_4layer_board_with_asymmetric_vias()
    no_vias = board_roi_thermal_3d_transient(
        board, refdes="U1", pins=("1",), power_w=0.8, side_mm=8.0,
        lateral_bc="adiabatic", include_vias=False, duration_s=2.0, dt_s=0.2,
    )
    with_vias = board_roi_thermal_3d_transient(
        board, refdes="U1", pins=("1",), power_w=0.8, side_mm=8.0,
        lateral_bc="adiabatic", include_vias=True, duration_s=2.0, dt_s=0.2,
    )
    assert with_vias["vias_in_roi"] == 4
    assert with_vias["final_peak_c"] < no_vias["final_peak_c"]
    assert with_vias["energy_rel"] < 1e-4

    # STEP-to-3D direct self-consistent coupling on identical bond resistance across pad 1 (vias)
    # and pad 2 (no vias): pad 1 stays cooler and therefore MUST carry strictly more heat Q_1 > Q_2!
    r1 = shapely.box(4.0, 6.0, 6.0, 10.0)
    r2 = shapely.box(10.0, 6.0, 12.0, 10.0)
    spec = 50e-6 / 50.0  # 50 um SnAgCu solder, k=50 W/(m K)
    g1 = r1.area * 1e-6 / spec
    g2 = r2.area * 1e-6 / spec
    iface = StepContactInterface(
        refdes="U1",
        layer="TopLayer",
        region=shapely.union_all([r1, r2]),
        resistance_k_w=1.0 / (g1 + g2),
        power_w=1.0,
        pad_patches=(
            PadContactPatch("1", r1, float(r1.area), g1, 1.0 / g1, spec),
            PadContactPatch("2", r2, float(r2.area), g2, 1.0 / g2, spec),
        ),
        total_specific_m2k_w=spec,
    )
    coupled = solve_step_contact_3d_thermal(
        board,
        iface,
        power_w=1.0,
        side_mm=12.0,
        lateral_bc="robin_25d",
        levels=(1,),
        nx_base=16,
        include_vias=True,
        include_radiation=False,
        max_iter=15,
        tol_k=1e-3,
    )
    assert coupled["converged"] is True
    assert coupled["energy_conservation_error_w"] < 1e-9
    assert coupled["max_star_node_err_k"] <= 1e-3
    q1 = coupled["per_pad"]["1"]["heat_w"]
    q2 = coupled["per_pad"]["2"]["heat_w"]
    assert q1 > q2 * 1.15, f"Expected via-backed pad 1 to draw more heat: q1={q1}, q2={q2}"
    assert math.isclose(q1 + q2, 1.0, rel_tol=1e-9)
    assert coupled["provenance"]["conservation"]["passed"] is True


def test_board_roi_transient_robin_25d_coupling_and_lag():
    """Verify fixed 2.5D interpolator and early-time lag for transient_25d vs steady_scaled_25d."""
    board = _make_4layer_board_with_asymmetric_vias()
    r_tr = board_roi_thermal_3d_transient(
        board,
        refdes="U1",
        pins=("1",),
        power_w=0.8,
        side_mm=8.0,
        lateral_bc="robin_25d",
        lateral_coupling="transient_25d",
        include_vias=True,
        include_radiation=False,
        duration_s=1.5,
        dt_s=0.3,
        time_scheme="crank_nicolson",
    )
    r_st = board_roi_thermal_3d_transient(
        board,
        refdes="U1",
        pins=("1",),
        power_w=0.8,
        side_mm=8.0,
        lateral_bc="robin_25d",
        lateral_coupling="steady_scaled_25d",
        include_vias=True,
        include_radiation=False,
        duration_s=1.5,
        dt_s=0.3,
        time_scheme="crank_nicolson",
    )
    assert r_tr["lateral_coupling_actual"] == "transient_25d"
    assert r_st["lateral_coupling_actual"] == "steady_scaled_25d"
    assert r_tr["energy_rel"] < 1e-3, f"transient_25d energy_rel={r_tr['energy_rel']}"
    assert r_st["energy_rel"] < 1e-3, f"steady_scaled_25d energy_rel={r_st['energy_rel']}"
    # At early time (first step), global board has not warmed up yet, so transient_25d <= steady.
    assert r_tr["peak_temp_c_series"][1] <= r_st["peak_temp_c_series"][1] + 1e-6
    assert r_tr["final_peak_c"] > 25.0


def test_step_contact_3d_transient_volterra_and_cpkg_damping():
    """Volterra step-response coupling captures C_pkg damping, via asymmetry, and energy balance."""
    from eprjphys.services.step_contact import solve_step_contact_3d_transient

    board = _make_4layer_board_with_asymmetric_vias()
    r1 = shapely.box(4.0, 6.0, 6.0, 10.0)
    r2 = shapely.box(10.0, 6.0, 12.0, 10.0)
    spec = 50e-6 / 50.0
    g1 = r1.area * 1e-6 / spec
    g2 = r2.area * 1e-6 / spec
    iface = StepContactInterface(
        refdes="U1",
        layer="TopLayer",
        region=shapely.union_all([r1, r2]),
        resistance_k_w=1.0 / (g1 + g2),
        power_w=1.0,
        pad_patches=(
            PadContactPatch("1", r1, float(r1.area), g1, 1.0 / g1, spec),
            PadContactPatch("2", r2, float(r2.area), g2, 1.0 / g2, spec),
        ),
        total_specific_m2k_w=spec,
    )
    tr0 = solve_step_contact_3d_transient(
        board,
        iface,
        power_w=1.0,
        package_capacitance_j_per_k=0.0,
        side_mm=12.0,
        lateral_bc="robin_25d",
        lateral_coupling="transient_25d",
        nx_base=12,
        include_vias=True,
        include_radiation=False,
        duration_s=2.0,
        dt_s=0.4,
    )
    tr_cap = solve_step_contact_3d_transient(
        board,
        iface,
        power_w=1.0,
        package_capacitance_j_per_k=0.25,
        side_mm=12.0,
        lateral_bc="robin_25d",
        lateral_coupling="transient_25d",
        nx_base=12,
        include_vias=True,
        include_radiation=False,
        duration_s=2.0,
        dt_s=0.4,
    )
    assert tr0["coupling_method"] == "volterra_step_response"
    assert tr0["converged"] is True and tr_cap["converged"] is True
    assert tr0["package_energy_rel"] < 1e-9
    assert tr_cap["package_energy_rel"] < 1e-9
    assert tr0["max_star_node_err_k"] <= 1e-6
    assert tr_cap["max_star_node_err_k"] <= 1e-6
    # Package heat capacity damps early and peak package temperature.
    assert tr_cap["package_temp_c_series"][1] < tr0["package_temp_c_series"][1]
    assert tr_cap["peak_package_temp_c"] < tr0["peak_package_temp_c"]
    # Via-backed pad 1 draws strictly more heat than pad 2.
    assert tr0["final_pad_heat_w"]["1"] > tr0["final_pad_heat_w"]["2"] * 1.15
    assert tr0["provenance"]["conservation"]["passed"] is True
    assert tr_cap["provenance"]["conservation"]["passed"] is True


def test_step_contact_3d_real_ocp_demo_board_end_to_end():
    """End-to-end OCP B-Rep STEP fixture -> 3D steady & transient coupled solve on demo board."""
    from pathlib import Path

    import pytest

    pytest.importorskip("OCP", minversion="8.0")
    from eprjphys.adapters import load_board
    from eprjphys.demo import demo_board_path
    from eprjphys.services.step_contact import (
        Bond,
        ContactSelection,
        Placement,
        solve_step_contact_3d_transient,
        step_contact,
    )

    step_file = Path(__file__).parent / "fixtures" / "public" / "thermal_feet.step"
    board = load_board(demo_board_path())
    pose = Placement(90, 43.91406, 7.3279, 0.1)
    selection = ContactSelection(
        "6b68147ac1f45f79cf12501e260c4ebdb65d90cf201f40ec1ede5973cd546ef2",
        "8.0.1.2",
        ((1, "2"), (2, "1"), (3, "1")),
    )
    _report, iface = step_contact(
        board,
        step_file,
        refdes="LED1",
        pins=("1", "2"),
        placement=pose,
        selection=selection,
        bonds=(Bond("solder", 100, 50),),
        specific_m2k_w=1e-6,
        power_w=0.12,
    )
    steady = solve_step_contact_3d_thermal(
        board,
        iface,
        power_w=0.12,
        side_mm=8.0,
        lateral_bc="robin_25d",
        levels=(1,),
        nx_base=10,
        include_vias=True,
        include_radiation=False,
        assume_nominal_materials=True,
    )
    assert steady["converged"] is True
    assert steady["energy_conservation_error_w"] < 1e-9
    assert steady["package_temp_c"] > 25.0

    trans = solve_step_contact_3d_transient(
        board,
        iface,
        power_w=0.12,
        package_capacitance_j_per_k=0.05,
        side_mm=8.0,
        lateral_bc="robin_25d",
        lateral_coupling="transient_25d",
        nx_base=10,
        include_vias=True,
        include_radiation=False,
        assume_nominal_materials=True,
        duration_s=1.0,
        dt_s=0.25,
    )
    assert trans["converged"] is True
    assert trans["package_energy_rel"] < 1e-9
    assert trans["peak_package_temp_c"] > 25.0
    assert trans["peak_package_temp_c"] <= steady["package_temp_c"] + 0.5


def test_step_contact_compact_rc_extraction_end_to_end():
    from pathlib import Path

    from eprjphys.adapters import load_board
    from eprjphys.demo import demo_board_path
    from eprjphys.services.step_contact import (
        Bond,
        ContactSelection,
        Placement,
        extract_step_contact_compact_rc,
        step_contact,
    )

    step_file = Path(__file__).parent / "fixtures" / "public" / "thermal_feet.step"
    board = load_board(demo_board_path())
    pose = Placement(90, 43.91406, 7.3279, 0.1)
    selection = ContactSelection(
        "6b68147ac1f45f79cf12501e260c4ebdb65d90cf201f40ec1ede5973cd546ef2",
        "8.0.1.2",
        ((1, "2"), (2, "1"), (3, "1")),
    )
    _report, iface = step_contact(
        board,
        step_file,
        refdes="LED1",
        pins=("1", "2"),
        placement=pose,
        selection=selection,
        bonds=(Bond("solder", 100, 50),),
        specific_m2k_w=1e-6,
        power_w=0.12,
    )
    res = extract_step_contact_compact_rc(
        board,
        iface,
        power_step_w=0.12,
        package_capacitance_j_per_k=0.05,
        side_mm=8.0,
        lateral_bc="robin_25d",
        lateral_coupling="transient_25d",
        refinement=1,
        nx_base=10,
        include_vias=True,
        include_radiation=False,
        assume_nominal_materials=True,
        duration_s=2.0,
        dt_s=0.25,
        n_stages=3,
        subckt_name="LED1_STEP_TH",
    )
    assert res["transient_conservation_passed"] is True
    assert res["package_energy_rel"] < 1e-6
    assert res["foster_cauer_check"]["max_freq_rel_err"] < 1e-9
    assert res["foster_cauer_check"]["dc_resistance_rel_err"] < 1e-9
    assert res["r_th_dc_k_w"] > 0.0
    assert ".SUBCKT LED1_STEP_TH_FOSTER" in res["spice_foster"]
    assert ".SUBCKT LED1_STEP_TH_CAUER" in res["spice_cauer"]
    assert res["confidence_level"] in ("verified", "screen_only")
    assert res["passed"] == (res["transient_conservation_passed"] and res["compact_passed"])
