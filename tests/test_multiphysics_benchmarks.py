"""Unified multi-physics standard verification benchmark suite (Directions 01-08).

Aggregates independent analytical, conservation, passivity, reciprocity, grid-refinement,
and cross-solver benchmarks spanning:
- 01 / 08: STEP package thermal contact transient -> Foster/Cauer SPICE compact RC
- 02 / 06: 3D multilayer via FEM grid convergence & fill-material electro-thermal coupling
- 03: IEC 61000-4-5 surge clamp/copper coupling & component-level ESD HBM analytical RLC
- 04: Coupled N-line MTL even/odd analytical verification, serpentine folding, EMI CMC filter
- 05: Power-aware IBIS SSN & rail bounce (zero-parasitic & KCL residual)
- 07: Anisotropic PCB thermal homogenization vs 3D FVM & 2.5D linear superposition matrix
"""

from __future__ import annotations

import cmath
import math
from pathlib import Path

import numpy as np
import shapely

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.services.step_contact import (
    Bond,
    ContactSelection,
    Placement,
    extract_step_contact_compact_rc,
    step_contact,
)
from eprjphys.solvers.emi_filter_cmc import EmiFilterSpec, analyze_emi_cmc_filter
from eprjphys.solvers.esd_waveform_suite import simulate_esd_rlc_discharge
from eprjphys.solvers.ibis_ssn_bounce import simulate_ibis_ssn_bounce
from eprjphys.solvers.mtl_coupled_bus import solve_mtl_sparameters
from eprjphys.solvers.pcb_thermal_homogenization import (
    StackupThermalLayer,
    homogenize_pcb_thermal_stackup,
)
from eprjphys.solvers.serpentine_skew_tuning import analyze_serpentine_delay
from eprjphys.solvers.surge_copper_coupling import (
    SurgeCopperSpec,
    simulate_surge_copper_coupling,
)
from eprjphys.solvers.thermal_placement_advisor import board_extract_thermal_coupling_matrix
from eprjphys.solvers.thermal_volume import Slab, SurfaceCooling, solve_coupon
from eprjphys.solvers.via_fem_3d import (
    MultilayerViaSection,
    ViaLayerConfig,
    solve_via_3d_grid_convergence,
)
from eprjphys.solvers.via_fill_thermal import compare_via_fill_3d

_BENCH_IBS = """
[IBIS Ver] 7.2
[File Name] bench_ssn.ibs
[Component] BENCH_DRV
[Package]
R_pkg   0.0    0.0    0.0
L_pkg   0.0nH  0.0nH  0.0nH
C_pkg   0.0pF  0.0pF  0.0pF
[Pin] signal_name model_name R_pin L_pin C_pin
1     D0          IO_DRV     NA    NA    NA

[Model] IO_DRV
Model_type Output
C_comp  1.0pF  0.8pF  1.2pF
[Voltage Range] 3.3V 3.0V 3.6V
[Pullup]
-1.0  0.05   0.04   0.06
 0.0  0.0    0.0    0.0
 3.3 -0.165 -0.14  -0.19
 4.3 -0.215 -0.18  -0.25
[Pulldown]
-1.0 -0.05  -0.04  -0.06
 0.0  0.0    0.0    0.0
 3.3  0.165  0.14   0.19
 4.3  0.215  0.18   0.25
[Ramp]
dV/dt_r 1.98/0.25n  1.8/0.35n  2.16/0.2n
dV/dt_f 1.98/0.25n  1.8/0.35n  2.16/0.2n
R_load  50ohm
"""


def _single_mode_s(
    gamma: complex, zc: complex, length_m: float, z0: float
) -> tuple[complex, complex]:
    ch = cmath.cosh(gamma * length_m)
    sh = cmath.sinh(gamma * length_m)
    denom = 2.0 * ch + (zc / z0 + z0 / zc) * sh
    return ((zc / z0 - z0 / zc) * sh) / denom, 2.0 / denom


def test_benchmark_d07_homogenization_vs_3d_fvm_and_superposition() -> None:
    """Direction 07: Stackup homogenization vs 3D FVM (<1e-5) & real-board superposition."""
    layers = (
        StackupThermalLayer("Top", thickness_mm=0.035, copper_fraction=1.0, k_cu_w_mk=385.0),
        StackupThermalLayer(
            "Core", thickness_mm=1.0, copper_fraction=0.0, k_diel_xy_w_mk=0.8, k_diel_z_w_mk=0.35
        ),
        StackupThermalLayer("Bot", thickness_mm=0.035, copper_fraction=1.0, k_cu_w_mk=385.0),
    )
    hom = homogenize_pcb_thermal_stackup(layers, via_count=0, roi_area_mm2=16.0)
    assert hom["confidence_level"] == "verified"

    bounds = (0.0, 0.0, 4.0, 4.0)
    vol = solve_coupon(
        bounds_mm=bounds,
        layers=(Slab(0.035, 385.0, 385.0), Slab(1.0, 0.8, 0.35), Slab(0.035, 385.0, 385.0)),
        source_mm=shapely.box(*bounds),
        power_w=1.0,
        cooling=SurfaceCooling(
            ambient_c=25.0, top_h_w_m2k=0.0, bottom_h_w_m2k=0.0, bottom_isothermal=True
        ),
        refinement=1,
    )
    dt_fvm = float(vol["peak_top_surface_c"]) - 25.0
    dt_hom = hom["r_z_bare_m2k_w"] / (16.0 * 1e-6)
    assert math.isclose(dt_fvm, dt_hom, rel_tol=1e-5)

    board = load_board(demo_board_path())
    sup = board_extract_thermal_coupling_matrix(
        board, {"U1": 0.4, "LDO1": 0.3}, dx_mm=1.5, ambient_c=25.0
    )
    assert sup["confidence_level"] == "verified"
    assert sup["max_superposition_err_k"] < 1e-10


def test_benchmark_d02_d06_via_grid_convergence_and_fill_3d() -> None:
    """Directions 02 & 06: 3D via multi-level refinement & 5-material electro-thermal fill."""
    sec = MultilayerViaSection(
        drill_mm=0.3,
        plating_mm=0.025,
        pad_mm=0.55,
        barrel_s_m=5.8e7,
        layers=(
            ViaLayerConfig("L1", 0.035, 5.8e7, has_pad=True, full_plane=True),
            ViaLayerConfig("L2", 0.035, 5.8e7, has_pad=True, full_plane=True),
        ),
        dielectric_gaps_mm=(1.0,),
    )
    conv = solve_via_3d_grid_convergence(sec, refinements=(1, 2, 3), current_a=1.0)
    assert len(conv["levels"]) == 3
    assert conv["levels"][0]["nodes"] < conv["levels"][1]["nodes"] < conv["levels"][2]["nodes"]

    fills = compare_via_fill_3d(
        drill_mm=0.30, plating_mm=0.025, board_thickness_mm=1.6, current_a=4.0, refinement=1
    )
    assert fills["confidence_level"] == "verified"
    assert len(fills["fills"]) == 5
    for row in fills["fills"]:
        assert row["conservation_passed"] is True
        assert row["kcl_rel"] < 1e-6
        assert row["energy_rel"] < 1e-6
        assert row["thermal_balance_rel"] < 1e-6


def test_benchmark_d03_surge_energy_and_esd_hbm_analytical() -> None:
    """Direction 03: IEC 61000-4-5 surge energy conservation & analytical HBM RLC waveform."""
    surge = simulate_surge_copper_coupling(
        SurgeCopperSpec(
            v_surge_v=1000.0,
            r_gen_ohm=2.0,
            waveform="8_20us",
            trace_width_mm=5.0,
            trace_thickness_mm=0.07,
            trace_length_mm=1.0,
            clamp_v_br_v=0.0,
            clamp_r_dyn_ohm=0.0,
            max_temp_c=300.0,
        ),
        duration_us=80.0,
        dt_us=0.05,
    )
    assert surge["circuit_energy_rel"] < 1e-7
    assert surge["thermal_energy_rel"] < 1e-7
    assert surge["max_kcl_err_v"] < 1e-9

    v0, r, ind_h, c = 2000.0, 1500.0, 7.5e-6, 100e-12
    esd = simulate_esd_rlc_discharge(
        "hbm", v_charge_v=v0, dut_v_hold_v=0.0, dut_r_on_ohm=0.0, duration_ns=400.0, dt_ns=0.1
    )
    assert esd["confidence_level"] == "verified"
    assert esd["energy_rel"] < 1e-6
    alpha = r / (2.0 * ind_h)
    disc = math.sqrt(alpha * alpha - 1.0 / (ind_h * c))
    s1, s2 = -alpha + disc, -alpha - disc
    t_s = np.asarray(esd["times_ns"]) * 1.0e-9
    i_ref = (v0 / (ind_h * (s1 - s2))) * (np.exp(s1 * t_s) - np.exp(s2 * t_s))
    peak_err = abs(float(np.max(esd["current_a_series"])) - float(np.max(i_ref))) / float(
        np.max(i_ref)
    )
    assert peak_err < 0.005


def test_benchmark_d04_mtl_analytical_serpentine_and_emi_passivity() -> None:
    """Direction 04: Lossy 2-line MTL even/odd match (<1e-10) + serpentine & EMI passivity."""
    f_hz = 2.5e9
    omega = 2.0 * math.pi * f_hz
    length_m = 0.08
    z0 = 50.0
    r_mat = np.array([[4.0, 0.4], [0.4, 4.0]])
    l_mat = np.array([[320e-9, 65e-9], [65e-9, 320e-9]])
    g_mat = np.array([[1e-3, -0.15e-3], [-0.15e-3, 1e-3]])
    c_mat = np.array([[120e-12, -22e-12], [-22e-12, 120e-12]])

    sol = solve_mtl_sparameters(
        r_mat, l_mat, g_mat, c_mat, length_m=length_m, freq_hz=f_hz, z0_ohm=z0
    )
    s = sol["s_matrix"]
    z_e = (r_mat[0, 0] + r_mat[0, 1]) + 1j * omega * (l_mat[0, 0] + l_mat[0, 1])
    z_o = (r_mat[0, 0] - r_mat[0, 1]) + 1j * omega * (l_mat[0, 0] - l_mat[0, 1])
    y_e = (g_mat[0, 0] + g_mat[0, 1]) + 1j * omega * (c_mat[0, 0] + c_mat[0, 1])
    y_o = (g_mat[0, 0] - g_mat[0, 1]) + 1j * omega * (c_mat[0, 0] - c_mat[0, 1])
    s11_e, s21_e = _single_mode_s(cmath.sqrt(z_e * y_e), cmath.sqrt(z_e / y_e), length_m, z0)
    s11_o, s21_o = _single_mode_s(cmath.sqrt(z_o * y_o), cmath.sqrt(z_o / y_o), length_m, z0)
    assert abs(s[0, 0] - 0.5 * (s11_e + s11_o)) < 1e-10
    assert abs(s[0, 1] - 0.5 * (s11_e - s11_o)) < 1e-10
    assert abs(s[2, 0] - 0.5 * (s21_e + s21_o)) < 1e-10
    assert abs(s[3, 0] - 0.5 * (s21_e - s21_o)) < 1e-10

    serp = analyze_serpentine_delay(
        n_legs=4, leg_length_mm=10.0, width_mm=0.15, spacing_mm=0.20, height_mm=0.12
    )
    assert serp["passive"] is True and serp["reciprocal"] is True
    assert serp["max_singular_value"] <= 1.0 + 1e-9
    assert serp["max_reciprocity_error"] <= 1e-9

    emi = analyze_emi_cmc_filter(
        EmiFilterSpec(
            l_cm_mh=2.0, c_y_nf=2.2, c_x1_uf=0.22, c_x2_uf=0.22, v_mains_rms=230.0, f_mains_hz=50.0
        )
    )
    assert emi["passive"] is True and emi["reciprocal"] is True
    assert emi["max_singular_value"] <= 1.0 + 1e-9
    assert emi["max_reciprocity_error"] <= 1e-9


def test_benchmark_d05_ibis_ssn_zero_parasitic_and_kcl() -> None:
    """Direction 05: Zero-parasitic SSN vanishes to <1e-12 V with KCL residual <1e-9 A."""
    res = simulate_ibis_ssn_bounce(
        _BENCH_IBS,
        n_aggressors=8,
        edge="falling",
        victim_state="low",
        r_vdd_ohm=0.0,
        l_vdd_nh=0.0,
        r_gnd_ohm=0.0,
        l_gnd_nh=0.0,
        c_pkg_nf=0.0,
    )
    assert res["max_kcl_residual_a"] < 1e-9
    assert res["max_gnd_bounce_v"] < 1e-12
    assert res["max_vdd_droop_v"] < 1e-12
    assert res["quiet_victim_peak_glitch_v"] < 1e-12


def test_benchmark_d01_d08_step_contact_compact_rc() -> None:
    """Directions 01 & 08: STEP 3D transient contact -> Foster/Cauer compact RC equivalence."""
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
        subckt_name="LED1_BENCH",
    )
    assert res["transient_conservation_passed"] is True
    assert res["package_energy_rel"] < 1e-6
    assert res["foster_cauer_check"]["max_freq_rel_err"] < 1e-9
    assert res["foster_cauer_check"]["dc_resistance_rel_err"] < 1e-9


def test_benchmark_w72_w79_exact_analytical_suite() -> None:
    """Waves 72-79: planar spiral, 3D spreading, decap ESR, Lorentz far-field & Navier PCB."""
    from eprjphys.solvers.busbar_lorentz_force import (
        BusbarFaultSpec,
        evaluate_busbar_lorentz_force,
    )
    from eprjphys.solvers.decap_bank_synthesizer import DecapCandidate, evaluate_pdn_decap_bank
    from eprjphys.solvers.pcb_modal_vibration import (
        PcbVibrationSpec,
        analyze_pcb_modal_vibration,
    )
    from eprjphys.solvers.planar_spiral_inductor import (
        PlanarSpiralSpec,
        analyze_planar_spiral_inductor,
    )
    from eprjphys.solvers.thermal_spreading_3d import (
        SpreadingPlateSpec,
        solve_thermal_spreading_3d,
    )

    # Wave 72: 1-turn square spiral vs exact Grover rectangular-bar formula
    sp = analyze_planar_spiral_inductor(
        PlanarSpiralSpec(n_turns=1, outer_diameter_mm=10.0, trace_width_mm=0.4)
    )
    s_m, wt_m = 9.6e-3, 0.435e-3
    mu0 = 4.0 * math.pi * 1e-7
    l_ref = (
        (2.0 * mu0 * s_m / math.pi)
        * (math.log(s_m / wt_m) + 0.72599 + 0.2235 * (wt_m / s_m))
        * 1e9
    )
    assert abs(sp["l_dc_nh"] - l_ref) / l_ref < 0.01

    # Wave 73: 3D analytical spreading 1D limit
    ts = solve_thermal_spreading_3d(
        SpreadingPlateSpec(plate_x_mm=30.0, plate_y_mm=20.0, source_x_mm=30.0, source_y_mm=20.0)
    )
    assert ts["r_spreading_avg_k_w"] < 1e-12

    # Wave 74: Single RLC capacitor SRF equals exact ESR
    cap = DecapCandidate("c100n", 0.1, 0.04, 0.5, 0.5)
    f_srf = 1.0 / (2.0 * math.pi * math.sqrt(1e-9 * 0.1e-6))
    ds = evaluate_pdn_decap_bank(
        {"c100n": 1},
        library=(cap,),
        r_vrm_ohm=math.inf,
        l_vrm_nh=math.inf,
        c_plane_pf=0.0,
        f_min_hz=f_srf * 0.5,
        f_max_hz=f_srf * 2.0,
        n_points=2001,
    )
    assert math.isclose(min(ds["z_mag_ohm"]), 0.04, rel_tol=1e-4)

    # Wave 78: Busbar far-field Dwight factor == 1.0
    bl = evaluate_busbar_lorentz_force(
        BusbarFaultSpec(i_peak_a=1000.0, bar_thickness_mm=1.0, bar_height_mm=1.0, spacing_mm=200.0)
    )
    assert abs(bl["dwight_ks"] - 1.0) < 1e-4

    # Wave 79: Isotropic SSSS Navier modal frequency
    pv = analyze_pcb_modal_vibration(
        PcbVibrationSpec(
            length_x_mm=100.0, width_y_mm=80.0, thickness_mm=1.6, e_x_gpa=22.0, nu_xy=0.14
        )
    )
    d_rig = 22e9 * (1.6e-3**3) / (12.0 * (1.0 - 0.14**2))
    f_ref = (
        0.5 * math.pi * math.sqrt(d_rig / (1900.0 * 1.6e-3)) * (1.0 / 0.1**2 + 1.0 / 0.08**2)
    )
    assert math.isclose(pv["f_1_hz"], f_ref, rel_tol=1e-12)


def test_benchmark_w81_w84_conservation_and_exact_synthesis() -> None:
    """Waves 81-84: 2D capacitor FVM, Buck Bode, enclosure balance & lossless RF match."""
    from eprjphys.solvers.dcdc_loop_bode import DcdcLoopSpec, analyze_dcdc_loop_bode
    from eprjphys.solvers.efield_breakdown_2d import solve_uniform_capacitor_2d
    from eprjphys.solvers.enclosure_thermal_box import (
        EnclosureThermalSpec,
        solve_enclosure_thermal_box,
    )
    from eprjphys.solvers.rf_matching_network import RfMatchSpec, synthesize_rf_matching_network

    cap = solve_uniform_capacitor_2d(100.0, 0.5, 4.0, er=4.4, nx=8, ny=8)
    assert cap["charge_balance_rel"] < 1e-10
    assert math.isclose(cap["e_max_kv_mm"], 0.2, rel_tol=1e-10)

    bode = analyze_dcdc_loop_bode(DcdcLoopSpec(v_in_v=12.0, v_out_v=3.3, i_load_a=3.0))
    assert bode["stable"] is True and bode["phase_margin_deg"] >= 45.0

    enc = solve_enclosure_thermal_box(EnclosureThermalSpec(power_w=15.0, wall_material="aluminum"))
    assert enc["global_energy_rel"] < 1e-10 and enc["max_nodal_rel"] < 1e-10

    rf = synthesize_rf_matching_network(
        RfMatchSpec(r_load_ohm=15.0, x_load_ohm=20.0, q_inductor=math.inf, q_capacitor=math.inf)
    )
    for sol in rf["solutions"]:
        assert sol["s11_f0_mag"] < 1e-12
        assert math.isclose(sol["max_power_sum"], 1.0, abs_tol=1e-12)


def test_benchmark_w86_w89_pde_unitary_dowell_and_foster() -> None:
    """Waves 86-89: 1D fuse balance, mixed-mode skew, Dowell DC limit & Foster step."""
    from eprjphys.solvers.mixed_mode_sparam import se4_to_mixed_mode
    from eprjphys.solvers.mosfet_soa_thermal import MosfetSoaSpec, evaluate_mosfet_soa
    from eprjphys.solvers.planar_transformer import (
        PlanarTransformerSpec,
        analyze_planar_transformer,
    )
    from eprjphys.solvers.trace_thermal_fuse_1d import (
        TraceFuse1DSpec,
        simulate_trace_thermal_fuse_1d,
    )

    tf = simulate_trace_thermal_fuse_1d(
        TraceFuse1DSpec(width_mm=0.6, neck_width_mm=0.15, current_a=18.0, dt_ms=0.1)
    )
    assert tf["energy_balance_rel"] < 1e-8 and tf["melted"] is True

    phi = 0.5
    p_del = cmath.exp(-1j * phi)
    s_se = np.array(
        [[0, 0, 1, 0], [0, 0, 0, p_del], [1, 0, 0, 0], [0, p_del, 0, 0]], dtype=np.complex128
    )
    s_mm = se4_to_mixed_mode(s_se)
    assert math.isclose(abs(s_mm[3, 0]), abs(math.sin(0.5 * phi)), abs_tol=1e-12)

    dc = analyze_planar_transformer(PlanarTransformerSpec(freq_khz=0.01))
    assert math.isclose(dc["ac_to_dc_ratio"], 1.0, rel_tol=1e-5)

    soa = evaluate_mosfet_soa(
        MosfetSoaSpec(pulse_width_ms=50.0, foster_stages=((0.2, 0.01), (0.8, 0.5)))
    )
    z_ref = 0.2 * (1.0 - math.exp(-0.05 / 0.002)) + 0.8 * (1.0 - math.exp(-0.05 / 0.4))
    assert math.isclose(soa["z_th_k_w"], z_ref, rel_tol=1e-12)


def test_benchmark_w91_w94_schelkunoff_engelmaier_audit_touchstone() -> None:
    """Waves 91-94: Schelkunoff SE, Engelmaier DNP, board audit & Touchstone round-trip."""
    from eprjphys.solvers.board_multiphysics_audit import run_board_multiphysics_audit
    from eprjphys.solvers.magnetic_shielding_2d import (
        EmShieldSpec,
        ShieldLayer,
        analyze_em_shielding,
    )
    from eprjphys.solvers.solder_joint_fatigue import (
        SolderFatigueSpec,
        evaluate_solder_joint_fatigue,
    )
    from eprjphys.solvers.touchstone_validator import export_and_validate_mtl_touchstone

    sh = analyze_em_shielding(EmShieldSpec(layers=(ShieldLayer("copper", 0.1),)))
    assert sh["max_schelkunoff_err_db"] < 1e-10

    sf = evaluate_solder_joint_fatigue(
        SolderFatigueSpec(
            t_min_c=20.0,
            t_max_c=65.0,
            cycles_per_day=1.0,
            field_t_min_c=20.0,
            field_t_max_c=65.0,
            field_cycles_per_day=1.0,
        )
    )
    assert math.isclose(sf["acceleration_factor"], 1.0, rel_tol=1e-12)

    ba = run_board_multiphysics_audit(load_board(demo_board_path()))
    assert ba["thermal_coupling"]["max_superposition_err_k"] < 1e-10

    tv = export_and_validate_mtl_touchstone(n_lines=2, n_freqs=24, fmt="RI")
    assert tv["roundtrip_max_err"] < 1e-9 and tv["passive"] is True and tv["reciprocal"] is True


def test_benchmark_w96_w99_tline_bms_led_cable_shield() -> None:
    """Waves 96-99: 2D FVM TEM duality, BMS KCL, LED 3-field balance, Schelkunoff DC limit."""
    from eprjphys.solvers.bms_cell_thermal import BmsPackSpec, solve_bms_cell_thermal
    from eprjphys.solvers.cable_shield_transfer import (
        CableShieldSpec,
        solve_cable_shield_transfer,
    )
    from eprjphys.solvers.led_electrothermal_optical import (
        LedThermalSpec,
        solve_led_electrothermal_optical,
    )
    from eprjphys.solvers.tline_fvm_2d import Tline2DSpec, solve_tline_fvm_2d

    tl = solve_tline_fvm_2d(
        Tline2DSpec(topology="stripline", width_mm=0.2, height_mm=0.2, er=3.8, refinement=1)
    )
    assert tl["duality_err"] < 1e-12 and tl["homogeneous_eps_err"] < 1e-9

    bms = solve_bms_cell_thermal(
        BmsPackSpec(n_parallel=4, total_current_a=80.0, topology="z_config")
    )
    assert bms["kcl_rel"] < 1e-12 and bms["thermal_balance_rel"] < 1e-10

    led = solve_led_electrothermal_optical(LedThermalSpec())
    assert led["energy_balance_err_w"] < 1e-12 and led["temp_balance_err_k"] < 1e-9

    cs = solve_cable_shield_transfer(
        CableShieldSpec(shield_type="solid_copper", freqs_hz=(1.0, 1.0e6, 1.0e9))
    )
    assert cs["provenance"]["conservation"]["low_freq_vs_r0_rel"] < 1e-5


def test_benchmark_w101_w104_cpwg_ldo_crystal_ntc() -> None:
    """Waves 101-104: CPWG duality, LDO thermal closure, BVD resonance & NTC self-heating."""
    from eprjphys.solvers.crystal_oscillator_margin import (
        CrystalOscSpec,
        analyze_crystal_oscillator_margin,
    )
    from eprjphys.solvers.ldo_thermal_psrr import (
        LdoThermalPsrrSpec,
        analyze_ldo_thermal_psrr,
    )
    from eprjphys.solvers.ntc_thermistor_budget import (
        NtcBudgetSpec,
        analyze_ntc_thermistor_budget,
    )
    from eprjphys.solvers.tline_fvm_2d import Tline2DSpec, solve_tline_fvm_2d

    cpwg = solve_tline_fvm_2d(
        Tline2DSpec(topology="cpwg", width_mm=0.35, height_mm=0.2, spacing_mm=0.15, er=4.2)
    )
    assert cpwg["duality_err"] < 1e-12 and cpwg["gauss_err"] < 1e-10

    ldo = analyze_ldo_thermal_psrr(LdoThermalPsrrSpec())
    assert ldo["temp_balance_err_k"] < 1e-12

    xtal = analyze_crystal_oscillator_margin(CrystalOscSpec(v_osc_pp_v=1.2))
    assert xtal["bvd_res_err_ohm"] < 1e-9 and abs(xtal["pull_ppm"]) < 1e-9

    ntc = analyze_ntc_thermistor_budget(NtcBudgetSpec())
    assert ntc["max_temp_balance_err_k"] < 1e-10


def test_benchmark_w106_w109_shunt_gate_flyback_stub() -> None:
    """Waves 106-109: shunt thermal, gate RLC, flyback energy ledger & bus ABCD."""
    from eprjphys.solvers.can_rs485_stub_reflection import (
        BusStubSpec,
        analyze_bus_stub_reflection,
    )
    from eprjphys.solvers.flyback_snubber_rcd import (
        FlybackSnubberSpec,
        analyze_flyback_snubber_rcd,
    )
    from eprjphys.solvers.gate_drive_ringing import (
        GateRingingSpec,
        analyze_gate_drive_ringing,
    )
    from eprjphys.solvers.shunt_kelvin_thermal import (
        ShuntKelvinSpec,
        analyze_shunt_kelvin_thermal,
    )

    sh = analyze_shunt_kelvin_thermal(ShuntKelvinSpec())
    assert sh["temp_balance_err_k"] < 1e-11

    gt = analyze_gate_drive_ringing(GateRingingSpec(r_g_ext_ohm=0.5, r_g_int_ohm=0.5))
    assert gt["peak_match_rel"] < 0.01

    fb = analyze_flyback_snubber_rcd(FlybackSnubberSpec())
    assert fb["energy_balance_rel"] < 1e-12

    bs = analyze_bus_stub_reflection(BusStubSpec(n_drops=0, stub_length_m=0.0, r_cable_ohm_m=0.0))
    assert bs["dc_err"] < 1e-9 and bs["overshoot_pct"] < 1.0


def test_benchmark_w111_w114_patch_wilkinson_adc_viastub() -> None:
    """Waves 111-114: patch synth, Wilkinson 3-port, ADC expm, via stub notch."""
    from eprjphys.solvers.adc_driver_settling import (
        AdcSettlingSpec,
        analyze_adc_driver_settling,
    )
    from eprjphys.solvers.microstrip_patch_antenna import (
        PatchAntennaSpec,
        analyze_microstrip_patch_antenna,
    )
    from eprjphys.solvers.via_stub_resonance import ViaStubSpec, analyze_via_stub_resonance
    from eprjphys.solvers.wilkinson_power_divider import (
        WilkinsonSpec,
        analyze_wilkinson_divider,
    )

    pa = analyze_microstrip_patch_antenna(PatchAntennaSpec(freq_ghz=2.45))
    assert pa["synthesis_rel_err"] < 1e-12 and pa["s11_inset_match"] < 1e-12

    wk = analyze_wilkinson_divider(WilkinsonSpec(alpha_db_per_m=0.0))
    assert wk["s11_f0_mag"] < 1e-12 and wk["s23_f0_mag"] < 1e-12 and wk["max_recip"] < 1e-12

    ad = analyze_adc_driver_settling(
        AdcSettlingSpec(r_filt_ohm=0.0, c_filt_pf=0.0, r_sw_ohm=40.0, c_sh_pf=30.0, t_acq_ns=12.0)
    )
    expected_uv = 3.3 * math.exp(-12.0e-9 / (40.0 * 30.0e-12)) * 1e6
    assert math.isclose(ad["settling_err_uv"], expected_uv, rel_tol=1e-12)

    vs = analyze_via_stub_resonance(ViaStubSpec(tan_d=0.0))
    assert vs["lossless_notch_mag"] < 1e-12 and vs["max_passivity"] <= 1.0 + 1e-12


def test_benchmark_w116_w119_branchline_poe_pfc_opamp() -> None:
    """Waves 116-119: branch-line 90, PoE power, PFC holdup & op-amp PM."""
    from eprjphys.solvers.branchline_coupler_90 import (
        BranchlineSpec,
        analyze_branchline_coupler,
    )
    from eprjphys.solvers.opamp_stability_cload import (
        OpampStabilitySpec,
        analyze_opamp_cload_stability,
    )
    from eprjphys.solvers.pfc_boost_harmonic import PfcBoostSpec, analyze_pfc_boost_bulk
    from eprjphys.solvers.poe_magnetics_thermal import (
        PoeMagneticsSpec,
        analyze_poe_magnetics,
    )

    bl = analyze_branchline_coupler(BranchlineSpec(alpha_db_per_m=0.0))
    assert bl["max_unitarity_err"] < 1e-12 and abs(bl["phase_diff_f0_deg"] - 90.0) < 1e-10

    poe = analyze_poe_magnetics(PoeMagneticsSpec())
    assert poe["power_balance_rel"] < 1e-12

    pfc = analyze_pfc_boost_bulk(PfcBoostSpec())
    assert pfc["energy_balance_rel"] < 1e-12

    op = analyze_opamp_cload_stability(OpampStabilitySpec(c_load_pf=0.0, open_loop_pm_deg=65.0))
    assert abs(op["phase_margin_deg"] - 65.0) < 0.5


def test_benchmark_w121_w124_usbpd_rogowski_fuse_acoustic() -> None:
    """Waves 121-124: USB-PD ledger, Rogowski quadrature, fuse I2t & A-weight."""
    from eprjphys.solvers.battery_fuse_coordination import (
        FuseCoordSpec,
        analyze_fuse_trace_coordination,
    )
    from eprjphys.solvers.pcb_rogowski_current_coil import (
        RogowskiCoilSpec,
        analyze_pcb_rogowski_coil,
    )
    from eprjphys.solvers.piezo_mlcc_acoustic import a_weight_db
    from eprjphys.solvers.usb_pd_cable_thermal import (
        UsbPdThermalSpec,
        analyze_usb_pd_thermal,
    )

    pd = analyze_usb_pd_thermal(UsbPdThermalSpec())
    assert pd["kcl_rel"] < 1e-12 and pd["power_balance_rel"] < 1e-12

    rg = analyze_pcb_rogowski_coil(RogowskiCoilSpec())
    assert rg["flux_quad_rel_err"] < 1e-12

    fc = analyze_fuse_trace_coordination(FuseCoordSpec(trace_width_mm=3.0, copper_oz=2.0))
    assert fc["status"] == "safe"

    assert abs(a_weight_db(1000.0)) < 1e-2


def test_benchmark_w126_w129_pde_filter_buck_slot() -> None:
    """Waves 126-129: 2D transient PDE, coupled BPF, buck energy & cavity mode."""
    from eprjphys.solvers.buck_output_ripple_esr import (
        BuckRippleSpec,
        analyze_buck_output_ripple,
    )
    from eprjphys.solvers.emc_enclosure_aperture_se import (
        EnclosureSlotSpec,
        analyze_enclosure_aperture_se,
    )
    from eprjphys.solvers.microstrip_coupled_filter import (
        CoupledFilterSpec,
        synthesize_coupled_line_filter,
    )
    from eprjphys.solvers.thermal_2d_transient_pde import (
        Thermal2DPdeSpec,
        solve_thermal_2d_transient_pde,
    )

    pde = solve_thermal_2d_transient_pde(Thermal2DPdeSpec())
    assert pde["energy_balance_rel"] < 1e-11

    flt = synthesize_coupled_line_filter(CoupledFilterSpec(alpha_db_per_m=0.0))
    assert flt["max_det_err"] < 1e-10 and flt["max_pass_err"] < 1e-11

    bk = analyze_buck_output_ripple(BuckRippleSpec())
    assert bk["energy_balance_rel"] < 1e-12

    sl = analyze_enclosure_aperture_se(EnclosureSlotSpec())
    f_exp = 0.5 * 299_792_458.0 * math.sqrt((1.0 / 0.2) ** 2 + (1.0 / 0.15) ** 2) * 1e-6
    assert math.isclose(sl["f_cavity_min_mhz"], f_exp, rel_tol=1e-12)


def test_benchmark_w131_w134_viaarray_ddr_tvs_inverter() -> None:
    """Waves 131-134: thermal via array, DDR fly-by, 8/20 surge & 3-ph inverter."""
    from eprjphys.solvers.ddr_flyby_timing_skew import DdrFlybySpec, analyze_ddr_flyby_timing
    from eprjphys.solvers.motor_inverter_loss_thermal import (
        Inverter3PhSpec,
        analyze_motor_inverter_3ph,
    )
    from eprjphys.solvers.pcb_thermal_via_3d_array import (
        ThermalViaArraySpec,
        analyze_thermal_via_array,
    )
    from eprjphys.solvers.tvs_surge_iec61000_4_5 import TvsSurgeSpec, analyze_tvs_surge_8_20

    va = analyze_thermal_via_array(ThermalViaArraySpec())
    assert va["cond_id_rel"] < 1e-12

    ddr = analyze_ddr_flyby_timing(DdrFlybySpec())
    assert ddr["invariant_err"] < 1e-12

    tvs = analyze_tvs_surge_8_20(TvsSurgeSpec())
    assert tvs["energy_balance_rel"] < 1e-12

    inv = analyze_motor_inverter_3ph(Inverter3PhSpec())
    assert inv["cond_id_rel"] < 1e-12 and inv["temp_balance_err_k"] < 1e-11


def test_benchmark_w136_w139_coax_classd_solar_ratrace() -> None:
    """Waves 136-139: coaxial via, Class-D LC, solar MPPT & rat-race coupler."""
    from eprjphys.solvers.class_d_lc_filter import ClassDFilterSpec, analyze_class_d_lc_filter
    from eprjphys.solvers.coaxial_via_transition import (
        CoaxialViaSpec,
        analyze_coaxial_via_transition,
    )
    from eprjphys.solvers.rf_rat_race_coupler import RatRaceSpec, analyze_rat_race_coupler
    from eprjphys.solvers.solar_mppt_string_thermal import (
        SolarStringSpec,
        analyze_solar_string_thermal,
    )

    cv = analyze_coaxial_via_transition(CoaxialViaSpec())
    assert cv["duality_rel"] < 1e-12 and cv["z_id_rel"] < 1e-12

    cd = analyze_class_d_lc_filter(ClassDFilterSpec())
    assert cd["dc_err"] < 1e-12 and cd["lossless_pass_err"] < 1e-12

    pv = analyze_solar_string_thermal(SolarStringSpec())
    assert pv["max_kcl_res_a"] < 1e-12 and pv["power_id_err_w"] < 1e-12

    rr = analyze_rat_race_coupler(RatRaceSpec())
    assert rr["max_unitarity_err"] < 1e-12 and rr["iso_f0_mag"] < 1e-12


def test_benchmark_w141_w144_llc_wpt_rtd_tc() -> None:
    """Waves 141-144: LLC FHA, SS-WPT coils, PT100 RTD & ITS-90 thermocouple."""
    from eprjphys.solvers.llc_resonant_fha import LlcResonantSpec, analyze_llc_resonant_fha
    from eprjphys.solvers.rtd_pt100_compensation import RtdPt100Spec, analyze_rtd_pt100
    from eprjphys.solvers.thermocouple_cjc_budget import (
        ThermocoupleSpec,
        analyze_thermocouple_cjc,
    )
    from eprjphys.solvers.wpt_coupled_coils import WptCoilSpec, analyze_wpt_coupled_coils

    assert analyze_llc_resonant_fha(LlcResonantSpec())["unity_gain_err"] < 1e-12
    wpt = analyze_wpt_coupled_coils(WptCoilSpec())
    assert wpt["kvl_res"] < 1e-12 and wpt["power_err_rel"] < 1e-12
    assert analyze_rtd_pt100(RtdPt100Spec(temp_c=-100.0))["roundtrip_err_k"] < 1e-10
    assert analyze_thermocouple_cjc(ThermocoupleSpec(tc_type="K"))["roundtrip_err_k"] < 1e-9


def test_benchmark_w146_w149_bga_stepper_tvseye_flex() -> None:
    """Waves 146-149: BGA EM, stepper chopper, TVS cap eye & FPC flex bend."""
    from eprjphys.solvers.bga_solder_ir_em import BgaBallIrSpec, analyze_bga_solder_ir_em
    from eprjphys.solvers.pcb_flex_bend_fatigue import (
        FlexBendSpec,
        analyze_pcb_flex_bend_fatigue,
    )
    from eprjphys.solvers.stepper_chopper_ripple import (
        StepperChopperSpec,
        analyze_stepper_chopper_ripple,
    )
    from eprjphys.solvers.tvs_cap_eye_impact import TvsEyeSpec, analyze_tvs_cap_eye_impact

    bga = analyze_bga_solder_ir_em(BgaBallIrSpec())
    assert bga["kcl_err_a"] < 1e-12 and bga["p_id_err_w"] < 1e-12
    assert analyze_stepper_chopper_ripple(StepperChopperSpec())["periodicity_err_a"] < 1e-12
    assert analyze_tvs_cap_eye_impact(TvsEyeSpec())["max_pass_err"] < 1e-12
    assert analyze_pcb_flex_bend_fatigue(FlexBendSpec())["geom_err_rel"] < 1e-12


def test_benchmark_w151_w154_deep_pde_suite() -> None:
    """Waves 151-154: N-cond FVM, PDN Helmholtz eigen, nonlinear ET FVM & axi 3D thermal."""
    from eprjphys.solvers.electrothermal_2d_fvm import (
        Electrothermal2DFvmSpec,
        solve_electrothermal_2d_fvm,
    )
    from eprjphys.solvers.multiconductor_fvm_2d import (
        MultiCond2DSpec,
        solve_multiconductor_fvm_2d,
    )
    from eprjphys.solvers.pdn_cavity_eigen_2d import (
        PdnCavityEigenSpec,
        solve_pdn_cavity_eigenmodes,
    )
    from eprjphys.solvers.thermal_3d_axi_transient import (
        AxiThermal3DSpec,
        solve_thermal_3d_axi_transient,
    )

    mc = solve_multiconductor_fvm_2d(MultiCond2DSpec(n_conductors=3, topology="stripline"))
    assert mc["sym_err"] < 1e-11 and mc["duality_err"] < 1e-11 and mc["spd_ok"]

    cav = solve_pdn_cavity_eigenmodes(PdnCavityEigenSpec(nx=40, ny=24))
    assert cav["max_rel_err_pct"] < 1.0

    et = solve_electrothermal_2d_fvm(Electrothermal2DFvmSpec(geometry="neck"))
    assert et["i_err_rel"] < 1e-11 and et["energy_err_rel"] < 1e-11

    ax = solve_thermal_3d_axi_transient(AxiThermal3DSpec())
    assert ax["energy_balance_rel"] < 1e-11


def test_benchmark_w156_w159_mna_eddy_peec_thermomech() -> None:
    """Waves 156-159: MNA PDN, 2D MQS eddy, 3D PEEC & 2D Q1 thermo-mechanics."""
    from eprjphys.solvers.eddy_current_2d_skin_fvm import (
        EddySkin2DSpec,
        solve_eddy_current_2d_skin,
    )
    from eprjphys.solvers.mna_pdn_transient_spice import MnaPdnSpec, solve_mna_pdn_transient
    from eprjphys.solvers.peec_3d_partial_inductance import (
        Peec3DLoopSpec,
        solve_peec_3d_partial_inductance,
    )
    from eprjphys.solvers.thermal_stress_2d_fem import (
        ThermoMech2DSpec,
        solve_thermal_stress_2d_fem,
    )

    mna = solve_mna_pdn_transient(MnaPdnSpec())
    assert mna["dc_err_v"] < 1e-12 and mna["max_kcl_res"] < 1e-11

    eddy = solve_eddy_current_2d_skin(EddySkin2DSpec(freq_khz=5000.0))
    assert eddy["power_err_rel"] < 1e-12 and eddy["fr_ratio"] > 1.2

    peec = solve_peec_3d_partial_inductance(Peec3DLoopSpec(n_bars=4))
    assert peec["sym_err"] < 1e-13 and peec["spd_ok"] and peec["neumann_err_rel"] < 1e-12

    tm = solve_thermal_stress_2d_fem(ThermoMech2DSpec(homogeneous_check=True))
    assert tm["max_strain_err"] < 1e-12 and tm["free_exp_rel_err"] < 1e-11


def test_benchmark_w161_w164_fdtd_hv_rect_bessel() -> None:
    """Waves 161-164: 1D FDTD TDR, 2D HV creepage, nonlinear rectifier & Bessel skin."""
    from eprjphys.solvers.bessel_skin_round_wire import (
        BesselSkinWireSpec,
        analyze_bessel_skin_round_wire,
    )
    from eprjphys.solvers.fdtd_1d_tline_tdr import FdtdTdrSpec, solve_fdtd_1d_tline_tdr
    from eprjphys.solvers.harmonic_balance_diode import (
        RectifierPeriodicSpec,
        solve_harmonic_balance_rectifier,
    )
    from eprjphys.solvers.poisson_2d_esd_creepage import (
        HvCreepage2DSpec,
        solve_poisson_2d_hv_creepage,
    )

    fu = solve_fdtd_1d_tline_tdr(FdtdTdrSpec(z_disc_ohm=50.0, load_type="matched"))
    assert abs(fu["gamma_min"]) < 1e-12 and abs(fu["gamma_max"]) < 1e-12

    pp = solve_poisson_2d_hv_creepage(HvCreepage2DSpec(parallel_plate_check=True))
    assert pp["pp_err_rel"] < 1e-12 and pp["charge_err_rel"] < 1e-12

    rc = solve_harmonic_balance_rectifier(RectifierPeriodicSpec())
    assert rc["power_err_rel"] < 1e-10 and rc["cycle_err_v"] < 1e-8

    bs = analyze_bessel_skin_round_wire(BesselSkinWireSpec(freq_mhz=500.0))
    assert bs["dc_r_err"] < 1e-12 and bs["dc_l_err"] < 1e-10 and bs["asymp_err_pct"] < 1.0


def test_benchmark_w166_w169_rom_bpde_lhs_redheffer() -> None:
    """Waves 166-169: Krylov thermal ROM, coupled board PDE, LHS yield & Redheffer."""
    from eprjphys.solvers.board_stackup_pde_audit import (
        BoardStackupPdeSpec,
        audit_board_stackup_pde,
    )
    from eprjphys.solvers.coupled_s_param_cascade_nport import (
        RedhefferChannelSpec,
        solve_redheffer_cascade,
    )
    from eprjphys.solvers.krylov_thermal_rom import (
        KrylovThermalRomSpec,
        solve_krylov_thermal_rom,
    )
    from eprjphys.solvers.lhs_monte_carlo_si_yield import (
        LhsSiYieldSpec,
        analyze_lhs_si_yield,
    )

    rom = solve_krylov_thermal_rom(KrylovThermalRomSpec())
    assert rom["dc_err_rel"] < 1e-10 and rom["max_trans_err_pct"] < 1.0

    bp = audit_board_stackup_pde(BoardStackupPdeSpec())
    assert bp["fvm_duality_err"] < 1e-11 and bp["cavity_rect_err_pct"] < 1.0

    ly = analyze_lhs_si_yield(LhsSiYieldSpec())
    assert ly["stratification_ok"] is True

    rh = solve_redheffer_cascade(
        RedhefferChannelSpec(alpha_db_per_m_at_1ghz=0.0, c_via_pf=0.0, l_pkg_nh=0.0)
    )
    assert rh["max_unitarity_err"] < 1e-12 and rh["zero_par_err"] < 1e-12


def test_benchmark_w171_w174_maggap_serdes_gan_homog3d() -> None:
    """Waves 171-174: magnetic gap FVM, SerDes eq/BER, GaN ODE & 3D thermal homog."""
    from eprjphys.solvers.gan_halfbridge_commutation_ode import (
        GanCommutationSpec,
        solve_gan_commutation_ode,
    )
    from eprjphys.solvers.magnetic_gap_fringing_2d import (
        MagGap2DSpec,
        solve_magnetic_gap_fringing_2d,
    )
    from eprjphys.solvers.serdes_pulse_eq_ber import (
        SerdesEqSpec,
        analyze_serdes_pulse_eq_ber,
    )
    from eprjphys.solvers.thermal_via_plane_homog_3d import (
        UnitCellHomog3DSpec,
        solve_thermal_homog_3d,
    )

    mg = solve_magnetic_gap_fringing_2d(MagGap2DSpec(ideal_1d_check=True))
    assert mg["flux_err_rel"] < 1e-11 and mg["ideal_err"] < 1e-11

    sd = analyze_serdes_pulse_eq_ber(
        SerdesEqSpec(il_nyq_db=0.0, ctle_boost_db=0.0, ffe_pre=0.0, ffe_post1=0.0, dfe_taps=0)
    )
    assert sd["identity_err_mv"] < 1e-6

    gn = solve_gan_commutation_ode(GanCommutationSpec())
    assert gn["energy_err_rel"] < 1e-5

    hm = solve_thermal_homog_3d(UnitCellHomog3DSpec())
    assert hm["wiener_bounds_ok"] and hm["flux_err_rel"] < 1e-11


def test_benchmark_w176_w179_pwm_siw_caf_bat() -> None:
    """Waves 176-179: PWM EMI, SIW waveguide, Fickian CAF & Li-ion 2-RC ECM."""
    from eprjphys.solvers.battery_pack_rc_ecm import BatteryEcmSpec, analyze_battery_2rc_ecm
    from eprjphys.solvers.pcb_moisture_caf_life import MoistureCafSpec, solve_pcb_moisture_caf
    from eprjphys.solvers.spwm_emi_spectrum import PwmEmiSpectrumSpec, analyze_pwm_emi_spectrum
    from eprjphys.solvers.waveguide_coax_modes import SiwWaveguideSpec, analyze_siw_waveguide

    assert analyze_pwm_emi_spectrum(PwmEmiSpectrumSpec())["parseval_rel"] < 1e-6
    assert analyze_siw_waveguide(SiwWaveguideSpec())["disp_id_rel"] < 1e-12
    assert solve_pcb_moisture_caf(MoistureCafSpec())["uptake_err_pct"] < 1.0
    bt = analyze_battery_2rc_ecm(BatteryEcmSpec())
    assert bt["soc_err"] < 1e-14 and bt["ss_power_err_rel"] < 1e-12


def test_benchmark_w181_w184_rad_cmos_meander_smfvm() -> None:
    """Waves 181-184: enclosure radiosity, CMOS runaway, meander ABCD & solder-mask FVM."""
    from eprjphys.solvers.cmos_dynamic_power_ir import (
        CmosRunawaySpec,
        analyze_cmos_thermal_runaway,
    )
    from eprjphys.solvers.pcb_solder_mask_er_fvm import (
        SolderMaskFvmSpec,
        solve_pcb_solder_mask_fvm,
    )
    from eprjphys.solvers.planar_meander_delay_coupling import (
        MeanderDelaySpec,
        analyze_meander_self_coupling,
    )
    from eprjphys.solvers.thermal_radiation_view_factor import (
        EnclosureRadSpec,
        solve_enclosure_radiosity,
    )

    rad = solve_enclosure_radiosity(EnclosureRadSpec())
    assert rad["row_err"] < 1e-12 and rad["recip_err"] < 1e-12 and rad["energy_err_rel"] < 1e-12
    cm = analyze_cmos_thermal_runaway(CmosRunawaySpec())
    assert not cm["runaway"] and cm["jac_crit_err"] < 1e-11 and cm["balance_err_k"] < 1e-11
    md = analyze_meander_self_coupling(MeanderDelaySpec())
    assert md["abcd_det_err"] < 1e-12 and 0.0 <= md["delay_eff_ps"] <= md["delay_geom_ps"]
    sm = solve_pcb_solder_mask_fvm(SolderMaskFvmSpec())
    assert sm["gauss_err"] < 1e-10 and sm["duality_err"] < 1e-12


def test_benchmark_w186_w189_viafix_th3d_acprox_ibis() -> None:
    """Waves 186-189: via fix loop, 3D transient FVM, 2D AC proximity & IBIS lossy."""
    from eprjphys.solvers.ac_proximity_2d_complex_fvm import (
        AcProximity2DSpec,
        solve_ac_proximity_2d_complex_fvm,
    )
    from eprjphys.solvers.board_via_electrothermal_fix import (
        ViaFixSpec,
        analyze_via_electrothermal_fix,
    )
    from eprjphys.solvers.ibis_lossy_channel_transient import (
        IbisLossyChannelSpec,
        solve_ibis_lossy_channel_transient,
    )
    from eprjphys.solvers.thermal_3d_transient_fvm import (
        Thermal3DTransientSpec,
        solve_thermal_3d_transient_fvm,
    )

    vf = analyze_via_electrothermal_fix(ViaFixSpec())
    assert vf["delta_r_elec_pct"] > 30.0 and vf["hom_flux_err"] < 1e-11
    th = solve_thermal_3d_transient_fvm(Thermal3DTransientSpec(uniform_1d_check=True, nx=4, ny=4))
    assert th["energy_err_rel"] < 1e-11 and th["ana_1d_err_rel"] < 1e-10
    ac = solve_ac_proximity_2d_complex_fvm(AcProximity2DSpec(freq_mhz=5.0))
    assert ac["power_err_rel"] < 1e-12 and ac["kcl_err"] < 1e-12 and ac["f_prox"] > 1.05
    ib = solve_ibis_lossy_channel_transient(IbisLossyChannelSpec())
    assert ib["driver_kcl_err_a"] < 1e-12 and ib["dc_loadline_err_v"] < 1e-9


def test_benchmark_w191_w194_gci_pulse_decap_timvoid() -> None:
    """Waves 191-194: adaptive GCI, pulsed Cu FVM, decap opt & TIM void 3D."""
    from eprjphys.solvers.adaptive_gci_2d_fvm import (
        AdaptiveGci2DSpec,
        solve_adaptive_gci_2d_fvm,
    )
    from eprjphys.solvers.pdn_decap_closed_loop_opt import (
        PdnDecapOptSpec,
        optimize_pdn_decaps,
    )
    from eprjphys.solvers.pulsed_copper_nonlinear_fvm import (
        PulsedCopperFvmSpec,
        solve_pulsed_copper_nonlinear_fvm,
    )
    from eprjphys.solvers.step_tim_void_3d_fvm import (
        StepTimVoid3DSpec,
        solve_step_tim_void_3d_fvm,
    )

    gc = solve_adaptive_gci_2d_fvm(AdaptiveGci2DSpec())
    assert gc["max_gauss_err"] < 1e-12 and gc["gci_fine_pct"] < 5.0
    pc = solve_pulsed_copper_nonlinear_fvm(
        PulsedCopperFvmSpec(h_sub_w_m2k=0.0, adiabatic_ends=True, n_steps=60)
    )
    assert pc["energy_err_rel"] < 1e-11 and pc["adiab_err_rel"] < 1e-4
    dc = optimize_pdn_decaps(PdnDecapOptSpec())
    assert (
        dc["passive"]
        and dc["inv_err"] < 1e-13
        and dc["worst_after_mohm"] < dc["worst_before_mohm"]
    )
    tv = solve_step_tim_void_3d_fvm(
        StepTimVoid3DSpec(void_area_fraction=0.0, uniform_1d_check=True)
    )
    assert tv["flux_err_rel"] < 1e-12 and tv["ana_1d_err_rel"] < 1e-12


def test_benchmark_w196_w199_via3d_fc_et3d_bundle() -> None:
    """Waves 196-199: 3D via GCI, Foster-Cauer, 3D electrothermal & signoff bundle."""
    from eprjphys.solvers.board_si_pdn_thermal_signoff_bundle import (
        SignoffBundleSpec,
        run_signoff_bundle,
    )
    from eprjphys.solvers.coupled_pcb_electrothermal_3d_picard import (
        ElectroThermal3DSpec,
        solve_electrothermal_3d_picard,
    )
    from eprjphys.solvers.thermal_foster_cauer_synthesis import (
        FosterCauerSpec,
        synthesize_foster_to_cauer,
    )
    from eprjphys.solvers.via_3d_fem_conductance_convergence import (
        Via3DConductanceSpec,
        solve_via_3d_conductance_gci,
    )

    v3 = solve_via_3d_conductance_gci(Via3DConductanceSpec(uniform_1d_check=True, n_base=4))
    assert v3["max_gauss_err"] < 1e-12 and v3["ana_1d_err_rel"] < 1e-12
    fc = synthesize_foster_to_cauer(FosterCauerSpec())
    assert fc["passive"] and fc["dc_sum_err"] < 1e-13 and fc["max_freq_err"] < 1e-12
    et = solve_electrothermal_3d_picard(ElectroThermal3DSpec())
    assert et["i_err"] < 1e-12 and et["e_err"] < 1e-11
    sb = run_signoff_bundle(SignoffBundleSpec())
    assert sb["all_conservation_passed"] is True


def test_benchmark_w201_w204_tune_mm4p_place_buck() -> None:
    """Waves 201-204: FVM width tune, mixed-mode 4p, thermal placement & Buck ODE."""
    from eprjphys.solvers.board_trace_impedance_tuning_loop import (
        ImpedanceTuneSpec,
        solve_impedance_tuning_loop,
    )
    from eprjphys.solvers.modal_s_param_mixed_mode_2d import (
        MixedMode2DSpec,
        solve_mixed_mode_s_params,
    )
    from eprjphys.solvers.spicelike_buck_avg_switch_ode import (
        BuckSwitchOdeSpec,
        solve_buck_switch_ode,
    )
    from eprjphys.solvers.thermal_hotspot_placement_sa_opt import (
        ThermalPlacementOptSpec,
        optimize_thermal_placement,
    )

    tn = solve_impedance_tuning_loop(ImpedanceTuneSpec())
    assert tn["converged"] and tn["max_duality_err"] < 1e-12
    mm = solve_mixed_mode_s_params(MixedMode2DSpec())
    assert mm["unitarity_err"] < 1e-13 and mm["scd21_mag"] < 1e-14
    pl = optimize_thermal_placement(ThermalPlacementOptSpec())
    assert pl["superpos_err_k"] < 1e-11 and pl["delta_t_drop_k"] > 0.5
    bk = solve_buck_switch_ode(BuckSwitchOdeSpec())
    assert bk["mode"] == "CCM" and bk["power_err_rel"] < 5e-3


def test_benchmark_w206_w210_cross_domain_and_suite() -> None:
    """Waves 206-210: STEP transient, AC pulse ET, IBIS+SSN & 9-engine benchmark suite."""
    from eprjphys.services.step_contact import run_step_transient_contact_from_file
    from eprjphys.solvers.ac_pulse_electrothermal_coupled import (
        AcPulseElectroThermalSpec,
        solve_ac_pulse_electrothermal,
    )
    from eprjphys.solvers.ibis_pdn_ssn_coupled import (
        IbisPdnSsnSpec,
        solve_ibis_pdn_ssn_coupled,
    )
    from eprjphys.solvers.multiphysics_core.benchmark_suite import (
        run_multiphysics_benchmark_suite,
    )

    st = run_step_transient_contact_from_file("tests/fixtures/public/thermal_feet.step")
    assert st["all_conservation_passed"] is True
    ap = solve_ac_pulse_electrothermal(AcPulseElectroThermalSpec(freq_mhz=5.0))
    assert ap["max_mqs_err"] < 1e-11 and ap["max_th_err"] < 1e-11
    sn = solve_ibis_pdn_ssn_coupled(IbisPdnSsnSpec())
    assert sn["eye_recovered_mv"] > 10.0 and sn["driver_kcl_err_a"] < 1e-12
    bs = run_multiphysics_benchmark_suite()
    assert bs["all_passed"] is True and bs["total"] == 200
