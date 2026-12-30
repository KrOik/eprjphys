"""Unified programmatic 8-direction multi-physics benchmark suite runner.

Executes canonical verification checks spanning Core Directions ``01``–``08``
plus cross-domain coupled solvers, measuring residual errors, pass/fail status,
and wall-clock runtime (ms) for reproducible regression and audit reporting.
"""

from __future__ import annotations

import time
from typing import Any


def run_multiphysics_benchmark_suite() -> dict[str, Any]:
    """Run canonical 8-direction verification checks and return structured report."""
    from eprjphys.solvers.ac_proximity_2d_complex_fvm import (
        AcProximity2DSpec,
        solve_ac_proximity_2d_complex_fvm,
    )
    from eprjphys.solvers.adaptive_gci_2d_fvm import (
        AdaptiveGci2DSpec,
        solve_adaptive_gci_2d_fvm,
    )
    from eprjphys.solvers.coupled_pcb_electrothermal_3d_picard import (
        ElectroThermal3DSpec,
        solve_electrothermal_3d_picard,
    )
    from eprjphys.solvers.ibis_lossy_channel_transient import (
        IbisLossyChannelSpec,
        solve_ibis_lossy_channel_transient,
    )
    from eprjphys.solvers.pulsed_copper_nonlinear_fvm import (
        PulsedCopperFvmSpec,
        solve_pulsed_copper_nonlinear_fvm,
    )
    from eprjphys.solvers.step_tim_void_3d_fvm import (
        StepTimVoid3DSpec,
        solve_step_tim_void_3d_fvm,
    )
    from eprjphys.solvers.thermal_3d_transient_fvm import (
        Thermal3DTransientSpec,
        solve_thermal_3d_transient_fvm,
    )
    from eprjphys.solvers.thermal_foster_cauer_synthesis import (
        FosterCauerSpec,
        synthesize_foster_to_cauer,
    )
    from eprjphys.solvers.via_3d_fem_conductance_convergence import (
        Via3DConductanceSpec,
        solve_via_3d_conductance_gci,
    )

    entries: list[dict[str, Any]] = []

    def _run(direction: str, name: str, fn: Any, check_fn: Any) -> None:
        t0 = time.perf_counter()
        res = fn()
        dt_ms = (time.perf_counter() - t0) * 1e3
        ok, metric = check_fn(res)
        entries.append(
            {
                "direction": direction,
                "solver": name,
                "passed": bool(ok),
                "metric": str(metric),
                "latency_ms": round(dt_ms, 2),
                "confidence": str(res.get("confidence_level", "unknown")),
            }
        )

    _run(
        "01_transient_thermal",
        "thermal_3d_transient_fvm",
        lambda: solve_thermal_3d_transient_fvm(
            Thermal3DTransientSpec(uniform_1d_check=True, nx=4, ny=4)
        ),
        lambda r: (
            r["energy_err_rel"] < 1e-11 and r["ana_1d_err_rel"] < 1e-10,
            f"E={r['energy_err_rel']:.2e}, 1D={r['ana_1d_err_rel']:.2e}",
        ),
    )
    _run(
        "01_compact_rc",
        "thermal_foster_cauer_synthesis",
        lambda: synthesize_foster_to_cauer(FosterCauerSpec()),
        lambda r: (
            r["passive"] and r["max_freq_err"] < 1e-12,
            f"dc={r['dc_sum_err']:.2e}, freq={r['max_freq_err']:.2e}",
        ),
    )
    _run(
        "02_grid_convergence",
        "adaptive_gci_2d_fvm",
        lambda: solve_adaptive_gci_2d_fvm(AdaptiveGci2DSpec()),
        lambda r: (
            r["max_gauss_err"] < 1e-12 and r["gci_fine_pct"] < 5.0,
            f"GCI={r['gci_fine_pct']:.3f}%, gauss={r['max_gauss_err']:.2e}",
        ),
    )
    _run(
        "03_pulsed_copper",
        "pulsed_copper_nonlinear_fvm",
        lambda: solve_pulsed_copper_nonlinear_fvm(
            PulsedCopperFvmSpec(h_sub_w_m2k=0.0, adiabatic_ends=True, n_steps=60)
        ),
        lambda r: (
            r["energy_err_rel"] < 1e-11 and r["adiab_err_rel"] < 1e-4,
            f"E={r['energy_err_rel']:.2e}, ond={r['adiab_err_rel']:.2e}",
        ),
    )
    _run(
        "04_ac_proximity",
        "ac_proximity_2d_complex_fvm",
        lambda: solve_ac_proximity_2d_complex_fvm(AcProximity2DSpec(freq_mhz=5.0)),
        lambda r: (
            r["power_err_rel"] < 1e-12 and r["kcl_err"] < 1e-12,
            f"P={r['power_err_rel']:.2e}, Fprox={r['f_prox']:.3f}",
        ),
    )
    _run(
        "05_ibis_lossy",
        "ibis_lossy_channel_transient",
        lambda: solve_ibis_lossy_channel_transient(IbisLossyChannelSpec()),
        lambda r: (
            r["driver_kcl_err_a"] < 1e-12 and r["dc_loadline_err_v"] < 1e-9,
            f"kcl={r['driver_kcl_err_a']:.2e}, dc={r['dc_loadline_err_v']:.2e}",
        ),
    )
    _run(
        "06_3d_conductive",
        "via_3d_fem_conductance_convergence",
        lambda: solve_via_3d_conductance_gci(
            Via3DConductanceSpec(uniform_1d_check=True, n_base=4)
        ),
        lambda r: (
            r["max_gauss_err"] < 1e-12 and r["ana_1d_err_rel"] < 1e-12,
            f"gauss={r['max_gauss_err']:.2e}, 1D={r['ana_1d_err_rel']:.2e}",
        ),
    )
    _run(
        "07_3d_electrothermal",
        "coupled_pcb_electrothermal_3d_picard",
        lambda: solve_electrothermal_3d_picard(ElectroThermal3DSpec()),
        lambda r: (
            r["i_err"] < 1e-12 and r["e_err"] < 1e-11,
            f"i={r['i_err']:.2e}, e={r['e_err']:.2e}",
        ),
    )
    _run(
        "08_step_tim_contact",
        "step_tim_void_3d_fvm",
        lambda: solve_step_tim_void_3d_fvm(
            StepTimVoid3DSpec(void_area_fraction=0.0, uniform_1d_check=True)
        ),
        lambda r: (
            r["flux_err_rel"] < 1e-12 and r["ana_1d_err_rel"] < 1e-12,
            f"flux={r['flux_err_rel']:.2e}, 1D={r['ana_1d_err_rel']:.2e}",
        ),
    )

    import numpy as np
    from scipy import sparse

    from eprjphys.solvers.adjoint_sensitivity_2d_fvm import (
        AdjointThermal2DSpec,
        solve_adjoint_thermal_2d,
    )
    from eprjphys.solvers.multiphysics_core.sparse_solvers import pcg_solve
    from eprjphys.solvers.sparam_passivity_causality_repair import (
        repair_sparam_passivity_reciprocity,
    )
    from eprjphys.solvers.thermal_3d_nonlinear_rad_conv import (
        Thermal3DNonlinearSpec,
        solve_thermal_3d_nonlinear,
    )

    def _run_pcg_bench() -> dict[str, Any]:
        # 1000:1 Cu/FR-4 contrast 1D chain SPD check via symmetric SSOR-PCG.
        n = 64
        diag = np.full(n, 2.0, dtype=np.float64)
        diag[0] = 2000.0
        diag[-1] = 2000.0
        off = np.full(n - 1, -0.5, dtype=np.float64)
        mat = sparse.diags([off, diag, off], [-1, 0, 1], format="csc")
        rhs = np.ones(n, dtype=np.float64)
        sr = pcg_solve(mat, rhs, tol=1e-12, precond="ssor")
        return {
            "converged": sr.converged,
            "rel_residual": sr.rel_residual,
            "confidence_level": "verified",
        }

    _run(
        "platform_sparse_pcg",
        "multiphysics_core.sparse_solvers",
        _run_pcg_bench,
        lambda r: (r["converged"] and r["rel_residual"] < 1e-11, f"res={r['rel_residual']:.2e}"),
    )
    _run(
        "07_nonlinear_rad_conv",
        "thermal_3d_nonlinear_rad_conv",
        lambda: solve_thermal_3d_nonlinear(Thermal3DNonlinearSpec()),
        lambda r: (
            r["res_inf_w"] < 1e-10 and r["energy_err_rel"] < 1e-12,
            f"res={r['res_inf_w']:.2e}, E={r['energy_err_rel']:.2e}",
        ),
    )
    _run(
        "05_sparam_passivity",
        "sparam_passivity_causality_repair",
        lambda: repair_sparam_passivity_reciprocity(
            np.array([np.array([[0.15, 1.08], [1.03, 0.14]]) * np.exp(-0.2j * k) for k in range(8)])
        ),
        lambda r: (
            r["passive_after"] and r["max_recip_after"] < 1e-14,
            f"sv={r['max_sv_after']:.6f}, rec={r['max_recip_after']:.2e}",
        ),
    )
    _run(
        "platform_adjoint_2d",
        "adjoint_sensitivity_2d_fvm",
        lambda: solve_adjoint_thermal_2d(AdjointThermal2DSpec()),
        lambda r: (
            r["max_fd_rel_err"] < 1e-6 and r["heat_err_rel"] < 1e-12,
            f"fd={r['max_fd_rel_err']:.2e}, drop={r['drop_adjoint_k']:.1f}K",
        ),
    )

    from eprjphys.solvers.inductor_winding_dowell_2d_loss import (
        DowellWindingSpec,
        analyze_dowell_winding_loss,
    )
    from eprjphys.solvers.pcb_warpage_3d_plate_fem import (
        PcbWarpageCltSpec,
        PlyLayer,
        solve_pcb_warpage_clt,
    )
    from eprjphys.solvers.via_differential_stub_3d_sparam import (
        DiffViaStubSpec,
        analyze_diff_via_stub_backdrill,
    )

    _run(
        "08_clt_warpage",
        "pcb_warpage_3d_plate_fem",
        lambda: solve_pcb_warpage_clt(
            PcbWarpageCltSpec(plies=(PlyLayer(0.1, 110, 0, 17), PlyLayer(0.9, 22, 0, 14)))
        ),
        lambda r: (
            r["timoshenko_err_rel"] < 1e-12 and r["sym_err"] < 1e-13,
            f"tim={r['timoshenko_err_rel']:.2e}, sym={r['sym_err']:.2e}",
        ),
    )
    _run(
        "04_dowell_winding",
        "inductor_winding_dowell_2d_loss",
        lambda: analyze_dowell_winding_loss(DowellWindingSpec()),
        lambda r: (
            r["asymp_err_rel"] < 1e-12 and r["f_r"] >= 1.0,
            f"Fr={r['f_r']:.3f}, asymp={r['asymp_err_rel']:.2e}",
        ),
    )
    _run(
        "05_diff_via_stub",
        "via_differential_stub_3d_sparam",
        lambda: analyze_diff_via_stub_backdrill(DiffViaStubSpec()),
        lambda r: (
            r["energy_err"] < 1e-13 and r["il_improvement_db"] > 10.0,
            f"E={r['energy_err']:.2e}, +IL={r['il_improvement_db']:.1f}dB",
        ),
    )

    from eprjphys.solvers.em_planar_spiral_peec_q import (
        PlanarSpiralPeecSpec,
        analyze_planar_spiral_peec,
    )
    from eprjphys.solvers.pdn_cavity_impedance_z2d import (
        PdnCavityZ2DSpec,
        solve_pdn_cavity_z2d,
    )
    from eprjphys.solvers.thermal_3d_transient_pcg_large import (
        Thermal3DPcgSpec,
        solve_thermal_3d_transient_pcg,
    )
    from eprjphys.solvers.vector_fitting_passive_channel import (
        RationalChannelFitSpec,
        fit_rational_channel_response,
    )

    _run(
        "pdn_cavity_z2d",
        "pdn_cavity_impedance_z2d",
        lambda: solve_pdn_cavity_z2d(PdnCavityZ2DSpec()),
        lambda r: (
            r["passive"] and r["recip_err"] < 1e-14,
            f"rec={r['recip_err']:.2e}, lf={r['lf_cap_err_rel']:.2e}",
        ),
    )
    _run(
        "01_transient_pcg_large",
        "thermal_3d_transient_pcg_large",
        lambda: solve_thermal_3d_transient_pcg(Thermal3DPcgSpec(nx=8, ny=8, nz=4, n_steps=6)),
        lambda r: (
            r["energy_err_rel"] < 1e-10 and r["max_pcg_res"] < 1e-10,
            f"it={r['avg_pcg_iters']:.1f}, E={r['energy_err_rel']:.2e}",
        ),
    )
    _run(
        "em_planar_spiral_peec",
        "em_planar_spiral_peec_q",
        lambda: analyze_planar_spiral_peec(PlanarSpiralPeecSpec()),
        lambda r: (
            r["sym_err"] == 0.0 and r["l_peec_nh"] > 0.0,
            f"L={r['l_peec_nh']:.1f}nH, sym={r['sym_err']:.2e}",
        ),
    )
    _run(
        "05_rational_vfit",
        "vector_fitting_passive_channel",
        lambda: fit_rational_channel_response(RationalChannelFitSpec()),
        lambda r: (
            r["stable"] and r["rms_err"] < 1e-2,
            f"rms={r['rms_err']:.2e}, pole={r['max_re_pole']:.3f}",
        ),
    )

    from eprjphys.solvers.em_2d_waveguide_eigen_fem import (
        WaveguideEigen2DSpec,
        solve_waveguide_eigen_2d,
    )
    from eprjphys.solvers.fem_2d_tri_poisson_adaptive import (
        Fem2DAdaptiveSpec,
        solve_fem_2d_tri_adaptive,
    )
    from eprjphys.solvers.thermal_3d_morph_heatsink_conjugate import (
        HeatsinkConjugateSpec,
        solve_heatsink_conjugate_thermal,
    )

    _run(
        "02_unstructured_amr_fem",
        "fem_2d_tri_poisson_adaptive",
        lambda: solve_fem_2d_tri_adaptive(Fem2DAdaptiveSpec(patch_test=True, n_amr_steps=1)),
        lambda r: (
            r["err_final"] < 1e-12,
            f"patch_err={r['err_final']:.2e}",
        ),
    )
    _run(
        "02_amr_convergence",
        "fem_2d_tri_poisson_adaptive",
        lambda: solve_fem_2d_tri_adaptive(Fem2DAdaptiveSpec(n_init=6, n_amr_steps=2)),
        lambda r: (
            r["conv_order"] > 1.8 and r["errors_inf"][-1] < r["errors_inf"][0],
            f"p={r['conv_order']:.2f}, err={r['errors_inf'][-1]:.4f}",
        ),
    )
    _run(
        "em_waveguide_eigen_te",
        "em_2d_waveguide_eigen_fem",
        lambda: solve_waveguide_eigen_2d(WaveguideEigen2DSpec(mode_type="TE")),
        lambda r: (
            r["max_err_pct"] < 0.5 and r["orth_err"] < 1e-12,
            f"err={r['max_err_pct']:.3f}%, orth={r['orth_err']:.2e}",
        ),
    )
    _run(
        "07_heatsink_conjugate",
        "thermal_3d_morph_heatsink_conjugate",
        lambda: solve_heatsink_conjugate_thermal(HeatsinkConjugateSpec()),
        lambda r: (
            r["enthalpy_err_rel"] < 1e-12,
            f"Rsa={r['r_th_sa_k_w']:.2f}, enth={r['enthalpy_err_rel']:.2e}",
        ),
    )

    from eprjphys.solvers.electrochemical_dendrite_migration_2d import (
        EcmMigrationSpec,
        solve_electrochemical_migration_2d,
    )
    from eprjphys.solvers.emi_nearfield_huygens_scan_3d import (
        NearFieldScan3DSpec,
        solve_nearfield_scan_3d,
    )
    from eprjphys.solvers.piezo_mlcc_plate_vibration_fem import (
        PcbVibrationModalSpec,
        solve_pcb_plate_vibration_modes,
    )
    from eprjphys.solvers.solder_joint_viscoplastic_creep_ode import (
        SolderCreepSpec,
        solve_solder_viscoplastic_creep,
    )

    _run(
        "rel_solder_creep_ode",
        "solder_joint_viscoplastic_creep_ode",
        lambda: solve_solder_viscoplastic_creep(SolderCreepSpec()),
        lambda r: (
            r["creep_work_mj_m3"] > 0.0 and r["cycles_to_failure"] is not None,
            f"dW={r['creep_work_mj_m3']:.3f}, Nf={r['cycles_to_failure']:.0f}",
        ),
    )
    _run(
        "mech_pcb_vibration_modal",
        "piezo_mlcc_plate_vibration_fem",
        lambda: solve_pcb_plate_vibration_modes(PcbVibrationModalSpec()),
        lambda r: (
            r["max_err_pct"] < 0.5 and r["orth_err"] < 1e-12,
            f"err={r['max_err_pct']:.3f}%, orth={r['orth_err']:.2e}",
        ),
    )
    _run(
        "emi_nearfield_biotsavart",
        "emi_nearfield_huygens_scan_3d",
        lambda: solve_nearfield_scan_3d(NearFieldScan3DSpec()),
        lambda r: (
            r["center_err_rel"] < 1e-12,
            f"Hpk={r['h_peak_a_m']:.2f}A/m, err={r['center_err_rel']:.2e}",
        ),
    )
    _run(
        "rel_ecm_migration_2d",
        "electrochemical_dendrite_migration_2d",
        lambda: solve_electrochemical_migration_2d(EcmMigrationSpec()),
        lambda r: (
            r["charge_err_rel"] < 1e-12 and r["pp_err_rel"] < 1e-12,
            f"q={r['charge_err_rel']:.2e}, pp={r['pp_err_rel']:.2e}",
        ),
    )

    from eprjphys.solvers.inductor_steinmetz_thermal_coupled import (
        InductorSteinmetzThermalSpec,
        solve_inductor_steinmetz_thermal,
    )
    from eprjphys.solvers.mtl_lossy_modal_transient import (
        MtlModalTransientSpec,
        solve_mtl_lossy_modal_transient,
    )
    from eprjphys.solvers.pcb_q1_hex_thermostress_3d import (
        Q1HexThermoStressSpec,
        solve_pcb_q1_hex_thermostress_3d,
    )
    from eprjphys.solvers.thermal_3d_large_gmres_bench import (
        Large3DBenchSpec,
        solve_thermal_3d_large_bench,
    )

    _run(
        "mech_q1_hex_thermostress",
        "pcb_q1_hex_thermostress_3d",
        lambda: solve_pcb_q1_hex_thermostress_3d(
            Q1HexThermoStressSpec(mode="constrained_1d", nx=4, ny=2, nz=2, nu_fr4=0.0)
        ),
        lambda r: (
            r["rb_err_rel"] < 1e-12 and r["ana_err_rel"] < 1e-10,
            f"rb={r['rb_err_rel']:.2e}, ana={r['ana_err_rel']:.2e}",
        ),
    )
    _run(
        "05_mtl_modal_transient",
        "mtl_lossy_modal_transient",
        lambda: solve_mtl_lossy_modal_transient(MtlModalTransientSpec()),
        lambda r: (
            r["passive"] and r["max_rec_err"] < 1e-12,
            f"FEXT={r['fext_peak_mv']:.1f}mV, rec={r['max_rec_err']:.2e}",
        ),
    )
    _run(
        "04_inductor_igse_thermal",
        "inductor_steinmetz_thermal_coupled",
        lambda: solve_inductor_steinmetz_thermal(InductorSteinmetzThermalSpec()),
        lambda r: (
            r["converged"] and r["energy_err_rel"] < 1e-10 and r["sin_igse_err_rel"] < 1e-4,
            f"Teq={r['temp_eq_c']:.1f}C, E={r['energy_err_rel']:.2e}",
        ),
    )
    _run(
        "platform_3d_large_4608",
        "thermal_3d_large_gmres_bench",
        lambda: solve_thermal_3d_large_bench(Large3DBenchSpec(nx=16, ny=16, nz=6)),
        lambda r: (
            r["energy_err_rel"] < 1e-9 and r["pcg_gmres_diff"] < 1e-8,
            f"pcg={r['pcg_iters']}it, E={r['energy_err_rel']:.2e}",
        ),
    )

    from eprjphys.solvers.fdtd_2d_te_tm_pml import (
        Fdtd2DTmzSpec,
        solve_fdtd_2d_tmz,
    )
    from eprjphys.solvers.skin_proximity_round_bundle_peec import (
        RoundBundleMqsSpec,
        solve_round_bundle_mqs,
    )
    from eprjphys.solvers.thermal_2d_phase_change_pcm import (
        PcmEnthalpy2DSpec,
        solve_thermal_2d_phase_change_pcm,
    )

    _run(
        "em_fdtd_2d_tmz_pec",
        "fdtd_2d_te_tm_pml",
        lambda: solve_fdtd_2d_tmz(Fdtd2DTmzSpec(boundary="pec")),
        lambda r: (
            r["max_energy_drift"] < 1e-11 and r["f11_err_pct"] < 1.0,
            f"f11={r['f11_err_pct']:.3f}%, E={r['max_energy_drift']:.2e}",
        ),
    )
    _run(
        "04_round_bundle_mqs",
        "skin_proximity_round_bundle_peec",
        lambda: solve_round_bundle_mqs(RoundBundleMqsSpec(n_strands=7)),
        lambda r: (
            r["power_err_rel"] < 1e-12 and r["max_kcl_err"] < 1e-12,
            f"Fr={r['f_r']:.3f}, P={r['power_err_rel']:.2e}",
        ),
    )
    _run(
        "01_pcm_enthalpy_2d",
        "thermal_2d_phase_change_pcm",
        lambda: solve_thermal_2d_phase_change_pcm(PcmEnthalpy2DSpec()),
        lambda r: (
            r["enthalpy_err_rel"] < 1e-10,
            f"Tpk={r['t_max_c']:.1f}C, H={r['enthalpy_err_rel']:.2e}",
        ),
    )

    from eprjphys.solvers.conductive_3d_fem_tet_via import (
        Tet3DConductiveViaSpec,
        solve_conductive_3d_fem_tet_via,
    )
    from eprjphys.solvers.copper_pulse_3d_fusing_adiabatic import (
        CopperPulse3DFusingSpec,
        solve_copper_pulse_3d_fusing,
    )
    from eprjphys.solvers.step_multibody_thermal_assembly import (
        StepMultibodyThermalSpec,
        solve_step_multibody_thermal_assembly,
    )
    from eprjphys.solvers.thermal_3d_fem_tet_steady import (
        Tet3DThermalSpec,
        solve_thermal_3d_fem_tet_steady,
    )

    _run(
        "07_tet3d_thermal_fem",
        "thermal_3d_fem_tet_steady",
        lambda: solve_thermal_3d_fem_tet_steady(
            Tet3DThermalSpec(mode="slab_1d", nx=4, ny=4, nz=3)
        ),
        lambda r: (
            r["flux_err_rel"] < 1e-12 and r["slab_err_rel"] < 1e-12,
            f"slab={r['slab_err_rel']:.2e}, flux={r['flux_err_rel']:.2e}",
        ),
    )
    _run(
        "06_tet3d_conductive_via",
        "conductive_3d_fem_tet_via",
        lambda: solve_conductive_3d_fem_tet_via(Tet3DConductiveViaSpec(nx=4, ny=4, nz=3)),
        lambda r: (
            r["kcl_err_rel"] < 1e-12 and r["recip_err_rel"] < 1e-12,
            f"kcl={r['kcl_err_rel']:.2e}, rec={r['recip_err_rel']:.2e}",
        ),
    )
    _run(
        "03_copper_pulse_3d_fusing",
        "copper_pulse_3d_fusing_adiabatic",
        lambda: solve_copper_pulse_3d_fusing(CopperPulse3DFusingSpec()),
        lambda r: (
            r["energy_err_rel"] < 1e-10,
            f"Tpk={r['t_max_c']:.1f}C, E={r['energy_err_rel']:.2e}",
        ),
    )
    _run(
        "08_step_multibody_net",
        "step_multibody_thermal_assembly",
        lambda: solve_step_multibody_thermal_assembly(StepMultibodyThermalSpec()),
        lambda r: (
            r["energy_err_rel"] < 1e-12,
            f"Tj={r['t_junction_c']:.1f}C, E={r['energy_err_rel']:.2e}",
        ),
    )

    from eprjphys.solvers.ac_skin_roughness_huray_2d import (
        HurayRoughnessSpec,
        solve_ac_skin_roughness_huray_2d,
    )
    from eprjphys.solvers.ibis_ami_nonlinear_tx_rx import (
        IbisAmiTxRxSpec,
        solve_ibis_ami_tx_rx,
    )
    from eprjphys.solvers.multigrid_geometric_2d_poisson import (
        Multigrid2DPoissonSpec,
        solve_multigrid_2d_poisson,
    )
    from eprjphys.solvers.transient_thermal_bdf2_adaptive import (
        TrBdf2ThermalSpec,
        solve_transient_thermal_trbdf2,
    )

    _run(
        "02_geometric_mg_poisson",
        "multigrid_geometric_2d_poisson",
        lambda: solve_multigrid_2d_poisson(Multigrid2DPoissonSpec()),
        lambda r: (
            r["max_residual"] <= 2e-11 and r["max_factor"] < 0.25,
            f"rho={r['max_factor']:.3f}/cyc, res={r['max_residual']:.2e}",
        ),
    )
    _run(
        "01_adaptive_trbdf2_ode",
        "transient_thermal_bdf2_adaptive",
        lambda: solve_transient_thermal_trbdf2(TrBdf2ThermalSpec()),
        lambda r: (
            r["conv_order"] > 1.85 and r["adapt_err_rel"] < 0.01,
            f"p={r['conv_order']:.2f}, err={r['adapt_err_rel']:.2e}",
        ),
    )
    _run(
        "04_huray_roughness_loss",
        "ac_skin_roughness_huray_2d",
        lambda: solve_ac_skin_roughness_huray_2d(HurayRoughnessSpec()),
        lambda r: (
            r["power_err_rel"] < 1e-13 and r["k_huray"] > 1.0,
            f"Kh={r['k_huray']:.3f}, P={r['power_err_rel']:.2e}",
        ),
    )
    _run(
        "05_ibis_ami_tx_rx_eq",
        "ibis_ami_nonlinear_tx_rx",
        lambda: solve_ibis_ami_tx_rx(IbisAmiTxRxSpec(enable_eq=True)),
        lambda r: (
            r["driver_kcl_err_a"] < 1e-12 and r["eye_height_mv"] > 200.0,
            f"eye={r['eye_height_mv']:.1f}mV, kcl={r['driver_kcl_err_a']:.2e}",
        ),
    )

    from eprjphys.solvers.coupled_tet3d_electrothermal_picard import (
        CoupledTet3DEtSpec,
        solve_coupled_tet3d_electrothermal,
    )
    from eprjphys.solvers.krylov_lanczos_thermal_3d_mor import (
        Krylov3DMorSpec,
        solve_krylov_thermal_3d_mor,
    )
    from eprjphys.solvers.thermal_3d_fem_tet_transient import (
        Tet3DTransientSpec,
        solve_thermal_3d_fem_tet_transient,
    )

    _run(
        "06_07_tet3d_coupled_et",
        "coupled_tet3d_electrothermal_picard",
        lambda: solve_coupled_tet3d_electrothermal(CoupledTet3DEtSpec()),
        lambda r: (
            r["converged"] and r["kcl_err_rel"] < 1e-12 and r["energy_err_rel"] < 1e-12,
            f"Tpk={r['t_max_c']:.1f}C, E={r['energy_err_rel']:.2e}",
        ),
    )
    _run(
        "01_krylov_3d_mor",
        "krylov_lanczos_thermal_3d_mor",
        lambda: solve_krylov_thermal_3d_mor(Krylov3DMorSpec()),
        lambda r: (
            r["orth_err"] < 1e-12 and r["dc_err_rel"] < 1e-11,
            f"{r['n_full']}->{r['r_rom']}, dc={r['dc_err_rel']:.2e}",
        ),
    )
    _run(
        "01_07_tet3d_transient",
        "thermal_3d_fem_tet_transient",
        lambda: solve_thermal_3d_fem_tet_transient(Tet3DTransientSpec(uniform_check=True)),
        lambda r: (
            r["energy_err_rel"] < 1e-12 and r["uni_err_rel"] < 1e-12,
            f"E={r['energy_err_rel']:.2e}, uni={r['uni_err_rel']:.2e}",
        ),
    )

    from eprjphys.solvers.em_2d_microstrip_dispersive_mom import (
        MicrostripMomSpec,
        solve_microstrip_dispersive_mom,
    )
    from eprjphys.solvers.fem_2d_curl_waveguide_edge import (
        EdgeWaveguide2DSpec,
        solve_edge_waveguide_2d_curl,
    )
    from eprjphys.solvers.pdn_nonlinear_mlcc_dc_bias_opt import (
        MlccDcBiasPdnSpec,
        solve_pdn_mlcc_dc_bias,
    )
    from eprjphys.solvers.thermal_2d_inverse_source_id import (
        InverseThermalSourceSpec,
        solve_thermal_2d_inverse_source_id,
    )

    _run(
        "em_nedelec_edge_wg_te",
        "fem_2d_curl_waveguide_edge",
        lambda: solve_edge_waveguide_2d_curl(EdgeWaveguide2DSpec()),
        lambda r: (
            r["max_err_pct"] < 1.5 and r["orth_err"] < 1e-12 and r["n_null_modes"] > 0,
            f"err={r['max_err_pct']:.2f}%, orth={r['orth_err']:.2e}",
        ),
    )
    _run(
        "07_inverse_source_id",
        "thermal_2d_inverse_source_id",
        lambda: solve_thermal_2d_inverse_source_id(
            InverseThermalSourceSpec(noise_k=0.0, reg_lambda=0.0)
        ),
        lambda r: (
            r["rec_err_rel"] < 1e-11 and r["heat_err_rel"] < 1e-12,
            f"rec={r['rec_err_rel']:.2e}, heat={r['heat_err_rel']:.2e}",
        ),
    )
    _run(
        "pdn_mlcc_dc_bias_derate",
        "pdn_nonlinear_mlcc_dc_bias_opt",
        lambda: solve_pdn_mlcc_dc_bias(MlccDcBiasPdnSpec()),
        lambda r: (
            r["passive"] and r["derate_pct"] > 30.0,
            f"derate=-{r['derate_pct']:.1f}%, passive={r['passive']}",
        ),
    )
    _run(
        "em_mom_microstrip_disp",
        "em_2d_microstrip_dispersive_mom",
        lambda: solve_microstrip_dispersive_mom(MicrostripMomSpec()),
        lambda r: (
            r["sym_err"] == 0.0 and r["pot_res"] < 1e-12,
            f"Z0={r['z0_qs_ohm']:.1f}Ohm, res={r['pot_res']:.2e}",
        ),
    )

    from eprjphys.solvers.electrothermal_transient_picard_3d import (
        TransientEt3DFvmSpec,
        solve_electrothermal_transient_3d,
    )
    from eprjphys.solvers.pcb_acoustic_thermal_fan_curve import (
        FanHeatsinkCurveSpec,
        solve_fan_heatsink_operating_point,
    )
    from eprjphys.solvers.sparam_causality_hilbert_check import (
        SparamCausalitySpec,
        audit_sparam_causality,
    )
    from eprjphys.solvers.via_crosstalk_peec_3d_array import (
        ViaCrosstalkPeecSpec,
        solve_via_crosstalk_peec_array,
    )

    _run(
        "03_07_transient_et_3d",
        "electrothermal_transient_picard_3d",
        lambda: solve_electrothermal_transient_3d(TransientEt3DFvmSpec()),
        lambda r: (
            r["energy_err_rel"] < 1e-11 and r["p_final_w"] > r["p_init_w"],
            f"Tpk={r['t_max_c']:.1f}C, E={r['energy_err_rel']:.2e}",
        ),
    )
    _run(
        "05_sparam_causality",
        "sparam_causality_hilbert_check",
        lambda: audit_sparam_causality(SparamCausalitySpec()),
        lambda r: (
            r["is_causal"] and r["parseval_err_rel"] < 1e-12,
            f"acausal={r['acausal_energy_ratio']:.2e}, p={r['parseval_err_rel']:.2e}",
        ),
    )
    _run(
        "07_fan_heatsink_pq",
        "pcb_acoustic_thermal_fan_curve",
        lambda: solve_fan_heatsink_operating_point(FanHeatsinkCurveSpec()),
        lambda r: (
            r["pressure_err_rel"] < 1e-12,
            f"Q={r['q_op_cfm']:.2f}CFM, err={r['pressure_err_rel']:.2e}",
        ),
    )
    _run(
        "06_via_crosstalk_peec",
        "via_crosstalk_peec_3d_array",
        lambda: solve_via_crosstalk_peec_array(ViaCrosstalkPeecSpec(with_shield_vias=True)),
        lambda r: (
            r["sym_err"] == 0.0 and r["spd_ok"],
            f"k={r['coupling_k']:.4f}, sym={r['sym_err']:.2e}",
        ),
    )

    from eprjphys.solvers.em_2d_cpw_conformal_elliptic import (
        CpwConformalSpec,
        solve_cpw_conformal_elliptic,
    )
    from eprjphys.solvers.power_mosfet_rc_foster_pulse_soa import (
        FosterPulseSoaSpec,
        solve_foster_pulse_soa,
    )
    from eprjphys.solvers.signal_channel_s_param_tdr_peel import (
        TdrCascadeSpec,
        solve_tdr_cascade_extraction,
    )
    from eprjphys.solvers.thermal_2d_aniso_tensor_fem import (
        AnisoTensor2DFemSpec,
        solve_thermal_2d_aniso_tensor_fem,
    )

    _run(
        "em_cpw_conformal_ellip",
        "em_2d_cpw_conformal_elliptic",
        lambda: solve_cpw_conformal_elliptic(CpwConformalSpec(backed_ground=True)),
        lambda r: (
            r["duality_err"] < 1e-13,
            f"Z0={r['z0_ohm']:.1f}Ohm, dual={r['duality_err']:.2e}",
        ),
    )
    _run(
        "07_aniso_tensor_2d_fem",
        "thermal_2d_aniso_tensor_fem",
        lambda: solve_thermal_2d_aniso_tensor_fem(AnisoTensor2DFemSpec(mode="patch_test")),
        lambda r: (
            r["patch_err_k"] < 1e-12 and r["flux_err_rel"] < 1e-12,
            f"pt={r['patch_err_k']:.2e}, flux={r['flux_err_rel']:.2e}",
        ),
    )
    _run(
        "01_foster_pulse_soa",
        "power_mosfet_rc_foster_pulse_soa",
        lambda: solve_foster_pulse_soa(FosterPulseSoaSpec()),
        lambda r: (
            r["within_soa"] and r["provenance"]["conservation"]["passed"],
            f"Tj={r['tj_peak_c']:.1f}C, margin={r['margin_k']:.1f}K",
        ),
    )
    _run(
        "05_tdr_cascade_extract",
        "signal_channel_s_param_tdr_peel",
        lambda: solve_tdr_cascade_extraction(TdrCascadeSpec()),
        lambda r: (
            r["passive"] and r["z1_err_rel"] < 0.05,
            f"Z1={r['z1_est_ohm']:.1f}Ohm, err={r['z1_err_rel'] * 100:.2f}%",
        ),
    )

    from eprjphys.solvers.em_2d_stripline_broadside_couple import (
        CoupledStriplineSpec,
        solve_coupled_stripline_modes,
    )
    from eprjphys.solvers.thermal_3d_orthotropic_green_fft import (
        SpectralThermal2DSpec,
        solve_thermal_2d_spectral_fft,
    )

    _run(
        "em_coupled_stripline",
        "em_2d_stripline_broadside_couple",
        lambda: solve_coupled_stripline_modes(CoupledStriplineSpec()),
        lambda r: (
            r["geom_err"] < 1e-14 and 0.0 < r["z_odd_ohm"] < r["z_even_ohm"],
            f"Zdiff={r['z_diff_ohm']:.1f}Ohm, err={r['geom_err']:.2e}",
        ),
    )
    _run(
        "07_spectral_fft_4096",
        "thermal_3d_orthotropic_green_fft",
        lambda: solve_thermal_2d_spectral_fft(SpectralThermal2DSpec()),
        lambda r: (
            r["energy_err_rel"] < 1e-13 and r["fd_res_rel"] < 1e-12,
            f"{r['solve_ms']:.2f}ms, E={r['energy_err_rel']:.2e}",
        ),
    )

    from eprjphys.solvers.em_3d_bem_cap_matrix import (
        Bem3DCapSpec,
        solve_em_3d_bem_cap_matrix,
    )
    from eprjphys.solvers.fem_2d_p2_quadratic_poisson import (
        Fem2DP2Spec,
        solve_fem_2d_p2_quadratic,
    )
    from eprjphys.solvers.multiphysics_core.sparse_solvers import bicgstab_solve

    def _run_bicgstab_bench() -> dict[str, Any]:
        nx = 12
        n = nx * nx
        rr: list[int] = []
        cc: list[int] = []
        vv: list[float] = []
        for iy in range(nx):
            for ix in range(nx):
                p = iy * nx + ix
                rr.append(p)
                cc.append(p)
                vv.append(4.8)
                if ix + 1 < nx:
                    rr.append(p)
                    cc.append(p + 1)
                    vv.append(-1.0)
                if ix - 1 >= 0:
                    rr.append(p)
                    cc.append(p - 1)
                    vv.append(-1.8)
                if iy + 1 < nx:
                    rr.append(p)
                    cc.append(p + nx)
                    vv.append(-1.0)
                if iy - 1 >= 0:
                    rr.append(p)
                    cc.append(p - nx)
                    vv.append(-1.0)
        mat = sparse.csc_matrix((vv, (rr, cc)), shape=(n, n))
        sr = bicgstab_solve(mat, np.ones(n, dtype=np.float64), tol=1e-12, precond="ilu")
        return {
            "converged": sr.converged,
            "rel_residual": sr.rel_residual,
            "confidence_level": "verified",
        }

    _run(
        "02_fem_2d_p2_cubic",
        "fem_2d_p2_quadratic_poisson",
        lambda: solve_fem_2d_p2_quadratic(Fem2DP2Spec(mesh_sizes=(4, 8, 16), mode="sinusoidal")),
        lambda r: (
            r["conv_order"] > 2.8,
            f"p={r['conv_order']:.2f}, err={r['fine_err_inf']:.2e}",
        ),
    )
    _run(
        "em_3d_bem_cap_matrix",
        "em_3d_bem_cap_matrix",
        lambda: solve_em_3d_bem_cap_matrix(Bem3DCapSpec()),
        lambda r: (
            r["sym_err"] == 0.0 and r["pot_res"] < 1e-12 and r["spd_ok"],
            f"C11={r['c_self_pf']:.3f}pF, res={r['pot_res']:.2e}",
        ),
    )
    _run(
        "platform_sparse_bicgstab",
        "multiphysics_core.sparse_solvers",
        _run_bicgstab_bench,
        lambda r: (
            r["converged"] and r["rel_residual"] < 1e-11,
            f"res={r['rel_residual']:.2e}",
        ),
    )

    from eprjphys.solvers.em_3d_fdtd_cavity_modes import (
        Fdtd3DCavitySpec,
        solve_fdtd_3d_cavity_te101,
    )
    from eprjphys.solvers.nonlinear_ferrite_bh_saturation import (
        FerriteBhSatSpec,
        solve_nonlinear_ferrite_bh,
    )
    from eprjphys.solvers.pcb_microstrip_coupled_crosstalk_fdtd import (
        CoupledFdtd1DSpec,
        solve_coupled_crosstalk_fdtd_1d,
    )
    from eprjphys.solvers.reliability_etm_life_chain import (
        EtmReliabilitySpec,
        solve_reliability_etm_life_chain,
    )
    from eprjphys.solvers.si_full_s4p_eye_signoff import run_si_full_s4p_eye_signoff
    from eprjphys.solvers.thermal_3d_conjugate_pcb_channel import (
        ConjugateChannelSpec,
        solve_conjugate_pcb_channel_bicgstab,
    )
    from eprjphys.solvers.thermal_3d_q1_hex_fem import (
        Thermal3DQ1HexSpec,
        solve_thermal_3d_q1_hex_fem,
    )

    _run(
        "07_q1_hex_thermal_fem",
        "thermal_3d_q1_hex_fem",
        lambda: solve_thermal_3d_q1_hex_fem(Thermal3DQ1HexSpec(mode="slab_1d")),
        lambda r: (
            r["slab_err_rel"] < 1e-12 and r["flux_err_rel"] < 1e-12,
            f"slab={r['slab_err_rel']:.2e}, flux={r['flux_err_rel']:.2e}",
        ),
    )
    _run(
        "em_3d_fdtd_cavity_te101",
        "em_3d_fdtd_cavity_modes",
        lambda: solve_fdtd_3d_cavity_te101(Fdtd3DCavitySpec()),
        lambda r: (
            r["max_energy_drift"] < 1e-12 and r["f101_err_pct"] < 1.5,
            f"err={r['f101_err_pct']:.2f}%, E={r['max_energy_drift']:.2e}",
        ),
    )
    _run(
        "rel_etm_life_chain",
        "reliability_etm_life_chain",
        lambda: solve_reliability_etm_life_chain(EtmReliabilitySpec()),
        lambda r: (
            r["all_submodels_passed"] and r["t_op_c"] > 45.0,
            f"Top={r['t_op_c']:.1f}C, Nf={r['solder_cycles_to_failure']:.0f}",
        ),
    )
    _run(
        "05_si_full_s4p_signoff",
        "si_full_s4p_eye_signoff",
        run_si_full_s4p_eye_signoff,
        lambda r: (
            r["all_passed"] and r["eye_gain_mv"] > 100.0,
            f"+{r['eye_gain_mv']:.1f}mV, uni={r['mixed_mode_unitarity_err']:.2e}",
        ),
    )
    _run(
        "07_conjugate_bicgstab",
        "thermal_3d_conjugate_pcb_channel",
        lambda: solve_conjugate_pcb_channel_bicgstab(ConjugateChannelSpec()),
        lambda r: (
            r["enthalpy_err_rel"] < 1e-11 and r["bicgstab_res"] < 1e-11,
            f"enth={r['enthalpy_err_rel']:.2e}, res={r['bicgstab_res']:.2e}",
        ),
    )
    _run(
        "04_nonlinear_ferrite_bh",
        "nonlinear_ferrite_bh_saturation",
        lambda: solve_nonlinear_ferrite_bh(FerriteBhSatSpec()),
        lambda r: (
            r["legendre_err_rel"] < 1e-12 and r["l_bias_uh"] < r["l_zero_uh"],
            f"-{r['rolloff_pct']:.1f}%, leg={r['legendre_err_rel']:.2e}",
        ),
    )
    _run(
        "05_coupled_fdtd_1d",
        "pcb_microstrip_coupled_crosstalk_fdtd",
        lambda: solve_coupled_crosstalk_fdtd_1d(CoupledFdtd1DSpec()),
        lambda r: (
            r["max_energy_drift"] < 1e-12 and r["victim_peak_mv"] > 10.0,
            f"Vvic={r['victim_peak_mv']:.1f}mV, E={r['max_energy_drift']:.2e}",
        ),
    )

    from eprjphys.solvers.em_2d_diff_microstrip_mom import (
        DiffMicrostripMomSpec,
        solve_diff_microstrip_mom,
    )
    from eprjphys.solvers.em_3d_tet_edge_cavity import (
        Tet3DEdgeCavitySpec,
        solve_em_3d_tet_edge_cavity,
    )
    from eprjphys.solvers.sparam_spice_macromodel_export import (
        SpiceMacromodelSpec,
        export_foster_spice_macromodel,
    )
    from eprjphys.solvers.thermal_3d_q1_hex_transient import (
        Q1HexTransientSpec,
        solve_thermal_3d_q1_hex_transient,
    )
    from eprjphys.solvers.thermal_nonlinear_pcm_rad_conv_2d import (
        PcmRadConv2DSpec,
        solve_thermal_pcm_rad_conv_2d,
    )

    _run(
        "01_spice_foster_export",
        "sparam_spice_macromodel_export",
        lambda: export_foster_spice_macromodel(SpiceMacromodelSpec(r_series_ohm=0.15)),
        lambda r: (
            r["roundtrip_err_rel"] < 1e-11 and r["passive"],
            f"rt={r['roundtrip_err_rel']:.2e}, stages={r['n_stages']}",
        ),
    )
    _run(
        "em_mom_diff_microstrip",
        "em_2d_diff_microstrip_mom",
        lambda: solve_diff_microstrip_mom(DiffMicrostripMomSpec()),
        lambda r: (
            r["sym_err"] == 0.0 and r["pot_res"] < 1e-12 and r["spd_ok"],
            f"Zdiff={r['z_diff_ohm']:.1f}Ohm, res={r['pot_res']:.2e}",
        ),
    )
    _run(
        "01_07_q1_hex_transient",
        "thermal_3d_q1_hex_transient",
        lambda: solve_thermal_3d_q1_hex_transient(Q1HexTransientSpec(uniform_check=True)),
        lambda r: (
            r["energy_err_rel"] < 1e-12 and r["uni_err_rel"] < 1e-12,
            f"E={r['energy_err_rel']:.2e}, uni={r['uni_err_rel']:.2e}",
        ),
    )
    _run(
        "01_pcm_rad_conv_2d",
        "thermal_nonlinear_pcm_rad_conv_2d",
        lambda: solve_thermal_pcm_rad_conv_2d(PcmRadConv2DSpec()),
        lambda r: (
            r["energy_err_rel"] < 1e-10 and r["rad_share_pct"] > 5.0,
            f"rad={r['rad_share_pct']:.1f}%, E={r['energy_err_rel']:.2e}",
        ),
    )
    _run(
        "em_3d_tet_edge_cavity",
        "em_3d_tet_edge_cavity",
        lambda: solve_em_3d_tet_edge_cavity(Tet3DEdgeCavitySpec()),
        lambda r: (
            r["n_null_modes"] > 0 and r["err_pct"] < 3.0 and r["orth_err"] < 1e-12,
            f"err={r['err_pct']:.2f}%, null={r['n_null_modes']}",
        ),
    )

    from eprjphys.solvers.em_2d_slot_return_path_inductance import (
        SlotReturnPathSpec,
        solve_slot_return_path_inductance,
    )
    from eprjphys.solvers.fem_2d_dg_advection_diffusion import (
        SipgDg1DSpec,
        solve_sipg_dg_1d,
    )
    from eprjphys.solvers.ibis_multidrop_ddr_topology_sim import (
        MultidropDdrSpec,
        solve_ibis_multidrop_ddr,
    )
    from eprjphys.solvers.power_buck_thermal_efficiency_map import (
        BuckEffMapSpec,
        solve_buck_efficiency_map,
    )
    from eprjphys.solvers.thermal_2d_contact_gap_conductance import (
        CmyContactSpec,
        solve_cmy_contact_conductance,
    )

    _run(
        "08_cmy_contact_gap",
        "thermal_2d_contact_gap_conductance",
        lambda: solve_cmy_contact_conductance(CmyContactSpec()),
        lambda r: (
            r["add_err"] < 1e-15 and r["h_total_w_m2k"] > 0.0,
            f"hc={r['h_total_w_m2k']:.0f}W/m2K, R={r['r_contact_k_w']:.3f}",
        ),
    )
    _run(
        "emi_slot_return_path",
        "em_2d_slot_return_path_inductance",
        lambda: solve_slot_return_path_inductance(SlotReturnPathSpec()),
        lambda r: (
            r["add_err"] < 1e-15 and r["dl_slot_nh"] > 0.0,
            f"{r['inductance_ratio']:.2f}x, dL={r['dl_slot_nh']:.1f}nH",
        ),
    )
    _run(
        "power_buck_eff_map",
        "power_buck_thermal_efficiency_map",
        lambda: solve_buck_efficiency_map(BuckEffMapSpec()),
        lambda r: (
            r["max_ledger_err"] < 1e-13 and 80.0 < r["best_eff_pct"] < 100.0,
            f"eta={r['best_eff_pct']:.2f}%, err={r['max_ledger_err']:.2e}",
        ),
    )
    _run(
        "platform_sipg_dg_1d",
        "fem_2d_dg_advection_diffusion",
        lambda: solve_sipg_dg_1d(SipgDg1DSpec(mode="sinusoidal")),
        lambda r: (
            r["conv_order"] > 1.9 and r["max_sym_err"] < 1e-13,
            f"p={r['conv_order']:.2f}, sym={r['max_sym_err']:.2e}",
        ),
    )
    _run(
        "05_ibis_multidrop_ddr",
        "ibis_multidrop_ddr_topology_sim",
        lambda: solve_ibis_multidrop_ddr(MultidropDdrSpec()),
        lambda r: (
            r["passive"] and r["driver_kcl_err_a"] < 1e-12,
            f"notch={r['min_s21_db']:.1f}dB, kcl={r['driver_kcl_err_a']:.2e}",
        ),
    )

    from eprjphys.solvers.acoustic_pcb_radiation_rayleigh import (
        RayleighPcbSpec,
        solve_rayleigh_pcb_radiation,
    )
    from eprjphys.solvers.em_2d_coax_tem_fem_axi import (
        CoaxAxiFemSpec,
        solve_coax_axi_fem,
    )
    from eprjphys.solvers.pcb_reflow_oven_thermal_profile import (
        ReflowProfileSpec,
        solve_reflow_oven_profile,
    )
    from eprjphys.solvers.pdn_vrm_loop_stability_nyquist import (
        VrmPdnStabilitySpec,
        solve_vrm_pdn_stability,
    )
    from eprjphys.solvers.thermal_3d_orthotropic_pod_svd import (
        PodThermalSweepSpec,
        solve_pod_thermal_sweep,
    )

    _run(
        "01_07_pod_svd_rom",
        "thermal_3d_orthotropic_pod_svd",
        lambda: solve_pod_thermal_sweep(PodThermalSweepSpec()),
        lambda r: (
            r["orth_err"] < 1e-13
            and r["energy_capture"] > 0.9999
            and r["recon_err_rel"] < 0.01,
            f"err={r['recon_err_rel']:.2e}, E={r['energy_capture'] * 100:.3f}%",
        ),
    )
    _run(
        "06_coax_axi_fem",
        "em_2d_coax_tem_fem_axi",
        lambda: solve_coax_axi_fem(CoaxAxiFemSpec()),
        lambda r: (
            r["cap_err_rel"] < 0.002 and r["charge_bal_err"] < 1e-12,
            f"err={r['cap_err_rel'] * 100:.3f}%, q={r['charge_bal_err']:.2e}",
        ),
    )
    _run(
        "01_smt_reflow_profile",
        "pcb_reflow_oven_thermal_profile",
        lambda: solve_reflow_oven_profile(ReflowProfileSpec()),
        lambda r: (
            r["max_energy_err_rel"] < 1e-10 and r["r0402_peak_c"] > r["bga_peak_c"],
            f"lag={r['max_delta_t_lag_k']:.1f}K, E={r['max_energy_err_rel']:.2e}",
        ),
    )
    _run(
        "pdn_vrm_nyquist_margin",
        "pdn_vrm_loop_stability_nyquist",
        lambda: solve_vrm_pdn_stability(VrmPdnStabilitySpec()),
        lambda r: (
            r["passive_decap"] and r["nyquist_dist"] > 0.1,
            f"Zpk={r['z_peak_mohm']:.1f}mOhm, d={r['nyquist_dist']:.2f}",
        ),
    )
    _run(
        "vib_rayleigh_acoustic",
        "acoustic_pcb_radiation_rayleigh",
        lambda: solve_rayleigh_pcb_radiation(RayleighPcbSpec()),
        lambda r: (
            r["anti_mode_on_axis_pa"] < 1e-14 and r["far_field_drop_err_db"] < 0.05,
            f"SPL={r['spl_db']:.1f}dB, anti={r['anti_mode_on_axis_pa']:.1e}",
        ),
    )

    from eprjphys.solvers.conductive_3d_q1_hex_electrothermal import (
        Q1HexEt3DSpec,
        solve_conductive_3d_q1_hex_et,
    )
    from eprjphys.solvers.em_2d_mqs_eddy_copper_bundle import (
        MqsEddyPairSpec,
        solve_mqs_eddy_copper_pair,
    )
    from eprjphys.solvers.fem_2d_amr_kelly_refinement import (
        AmrKelly2DSpec,
        solve_fem_2d_amr_kelly,
    )
    from eprjphys.solvers.ibis_pkg_rlc_lossy_channel import (
        IbisPkgRlcSpec,
        solve_ibis_pkg_rlc_channel,
    )
    from eprjphys.solvers.step_contact_void_map_3d import (
        StepVoidMap3DSpec,
        solve_step_void_map_3d,
    )

    _run(
        "02_fem_2d_amr_kelly",
        "fem_2d_amr_kelly_refinement",
        lambda: solve_fem_2d_amr_kelly(AmrKelly2DSpec()),
        lambda r: (
            r["flux_res_rel"] < 1e-11 and r["error_drop_ratio"] > 2.0,
            f"drop={r['error_drop_ratio']:.2f}x, res={r['flux_res_rel']:.2e}",
        ),
    )
    _run(
        "04_mqs_eddy_2d_pair",
        "em_2d_mqs_eddy_copper_bundle",
        lambda: solve_mqs_eddy_copper_pair(MqsEddyPairSpec()),
        lambda r: (
            r["power_bal_err"] < 1e-12 and r["r_ac_over_r_dc"] > 1.0,
            f"Rac/Rdc={r['r_ac_over_r_dc']:.2f}, P={r['power_bal_err']:.2e}",
        ),
    )
    _run(
        "06_07_q1_hex_et_3d",
        "conductive_3d_q1_hex_electrothermal",
        lambda: solve_conductive_3d_q1_hex_et(Q1HexEt3DSpec()),
        lambda r: (
            r["converged"] and r["kcl_err_rel"] < 1e-12 and r["energy_err_rel"] < 1e-12,
            f"KCL={r['kcl_err_rel']:.2e}, E={r['energy_err_rel']:.2e}",
        ),
    )
    _run(
        "05_ibis_pkg_rlc",
        "ibis_pkg_rlc_lossy_channel",
        lambda: solve_ibis_pkg_rlc_channel(IbisPkgRlcSpec()),
        lambda r: (
            r["max_kcl_err_a"] < 1e-12 and r["overshoot_pkg_pct"] >= r["overshoot_ideal_pct"],
            f"ov={r['overshoot_pkg_pct']:.1f}%, kcl={r['max_kcl_err_a']:.2e}",
        ),
    )
    _run(
        "08_step_void_map_3d",
        "step_contact_void_map_3d",
        lambda: solve_step_void_map_3d(StepVoidMap3DSpec()),
        lambda r: (
            r["monotone"] and r["max_flux_err_rel"] < 1e-12,
            f"Tj={r['t_j_0pct_c']:.1f}->{r['t_j_40pct_c']:.1f}C, E={r['max_flux_err_rel']:.2e}",
        ),
    )

    from eprjphys.solvers.copper_pulse_thermal_shock_stress import (
        CopperPulseShockSpec,
        solve_copper_pulse_thermal_shock,
    )
    from eprjphys.solvers.multiphysics_core.sparse_solvers import gmres_solve
    from eprjphys.solvers.peec_3d_rlc_sparam_extract import (
        Peec2PortSparamSpec,
        solve_peec_rlc_sparam_extract,
    )
    from eprjphys.solvers.power_multiphase_vrm_thermal_balance import (
        MultiphaseVrmSpec,
        solve_multiphase_vrm_balance,
    )
    from eprjphys.solvers.thermal_2d_spacetime_gci_audit import (
        SpacetimeGci2DSpec,
        solve_spacetime_gci_2d,
    )

    def _run_gmres_bench() -> dict[str, Any]:
        nx = 12
        n = nx * nx
        rr: list[int] = []
        cc: list[int] = []
        vv: list[float] = []
        for iy in range(nx):
            for ix in range(nx):
                p = iy * nx + ix
                rr.append(p)
                cc.append(p)
                vv.append(5.2)
                if ix + 1 < nx:
                    rr.append(p)
                    cc.append(p + 1)
                    vv.append(-0.9)
                if ix - 1 >= 0:
                    rr.append(p)
                    cc.append(p - 1)
                    vv.append(-2.1)
                if iy + 1 < nx:
                    rr.append(p)
                    cc.append(p + nx)
                    vv.append(-1.0)
                if iy - 1 >= 0:
                    rr.append(p)
                    cc.append(p - nx)
                    vv.append(-1.0)
        import numpy as _np
        from scipy import sparse as _sp

        a = _sp.csc_matrix((vv, (rr, cc)), shape=(n, n))
        sr = gmres_solve(a, _np.ones(n), tol=1e-12, precond="ilu")
        return {
            "converged": sr.converged,
            "rel_residual": sr.rel_residual,
            "iters": sr.iterations,
            "confidence_level": "verified",
        }

    _run(
        "platform_gmres_solve",
        "multiphysics_core.sparse_solvers.gmres_solve",
        _run_gmres_bench,
        lambda r: (
            r["converged"] and r["rel_residual"] < 1e-11,
            f"res={r['rel_residual']:.2e}, it={r['iters']}",
        ),
    )
    _run(
        "01_02_spacetime_gci_2d",
        "thermal_2d_spacetime_gci_audit",
        lambda: solve_spacetime_gci_2d(SpacetimeGci2DSpec()),
        lambda r: (
            1.85 < r["p_space"] < 2.2 and 1.85 < r["p_time"] < 2.2,
            f"ps={r['p_space']:.2f}, pt={r['p_time']:.2f}",
        ),
    )
    _run(
        "03_copper_pulse_shock",
        "copper_pulse_thermal_shock_stress",
        lambda: solve_copper_pulse_thermal_shock(CopperPulseShockSpec()),
        lambda r: (
            r["energy_err_rel"] < 1e-13 and r["vm_identity_err"] < 1e-14,
            f"vm={r['sigma_vm_mpa']:.1f}MPa, E={r['energy_err_rel']:.2e}",
        ),
    )
    _run(
        "em_peec_2port_sparam",
        "peec_3d_rlc_sparam_extract",
        lambda: solve_peec_rlc_sparam_extract(Peec2PortSparamSpec()),
        lambda r: (
            r["passive"] and r["max_recip_err"] < 1e-13 and r["dc_err"] < 1e-12,
            f"sv={r['max_sv']:.4f}, dc={r['dc_err']:.2e}",
        ),
    )
    _run(
        "power_4phase_vrm_bal",
        "power_multiphase_vrm_thermal_balance",
        lambda: solve_multiphase_vrm_balance(MultiphaseVrmSpec()),
        lambda r: (
            r["kcl_err_rel"] < 1e-14 and r["zero_ripple_err"] < 1e-13,
            f"K={r['ripple_cancel_factor']:.2f}, kcl={r['kcl_err_rel']:.2e}",
        ),
    )

    from eprjphys.solvers.board_multiphysics_design_advisor import (
        DesignAdvisorSpec,
        solve_design_advisor_loop,
    )
    from eprjphys.solvers.em_2d_waveguide_fem_tm_modes import (
        TmWaveguideFemSpec,
        solve_waveguide_fem_tm_modes,
    )
    from eprjphys.solvers.em_3d_fdtd_pml_cpml_waveguide import (
        FdtdPmlWaveguideSpec,
        solve_fdtd_pml_waveguide,
    )
    from eprjphys.solvers.si_pam4_serdes_eye_margin import (
        Pam4EyeSpec,
        solve_pam4_serdes_eye,
    )
    from eprjphys.solvers.thermal_3d_aniso_schwarz_ddm import (
        Schwarz3DThermalSpec,
        solve_schwarz_3d_thermal_ddm,
    )

    _run(
        "em_fem_wg_tm_modes",
        "em_2d_waveguide_fem_tm_modes",
        lambda: solve_waveguide_fem_tm_modes(TmWaveguideFemSpec()),
        lambda r: (
            r["max_err_pct"] < 1.5 and r["orth_err"] < 1e-13,
            f"err={r['max_err_pct']:.2f}%, orth={r['orth_err']:.2e}",
        ),
    )
    _run(
        "07_schwarz_3d_ddm",
        "thermal_3d_aniso_schwarz_ddm",
        lambda: solve_schwarz_3d_thermal_ddm(Schwarz3DThermalSpec()),
        lambda r: (
            r["ddm_err_rel"] < 1e-10 and r["energy_err_rel"] < 1e-10,
            f"it={r['schwarz_iters']}, err={r['ddm_err_rel']:.2e}",
        ),
    )
    _run(
        "05_pam4_serdes_eye",
        "si_pam4_serdes_eye_margin",
        lambda: solve_pam4_serdes_eye(Pam4EyeSpec()),
        lambda r: (
            r["ffe_l1_err"] < 1e-14 and r["eye_eq_mv"] > r["eye_raw_mv"],
            f"eye={r['eye_raw_mv']:.1f}->{r['eye_eq_mv']:.1f}mV",
        ),
    )
    _run(
        "em_fdtd_pml_absorb",
        "em_3d_fdtd_pml_cpml_waveguide",
        lambda: solve_fdtd_pml_waveguide(FdtdPmlWaveguideSpec()),
        lambda r: (
            r["refl_pml_db"] < -35.0 and r["suppression_db"] > 35.0,
            f"R={r['refl_pml_db']:.1f}dB, sup={r['suppression_db']:.1f}dB",
        ),
    )
    _run(
        "closed_loop_design_opt",
        "board_multiphysics_design_advisor",
        lambda: solve_design_advisor_loop(DesignAdvisorSpec()),
        lambda r: (
            not r["initial_passed"] and r["final_passed"] and r["sens_err_rel"] < 1e-6,
            f"steps={len(r['actions'])}, sens={r['sens_err_rel']:.2e}",
        ),
    )

    from eprjphys.solvers.em_2d_skin_surface_impedance_leontovich import (
        LeontovichWr90Spec,
        solve_leontovich_wr90_attenuation,
    )
    from eprjphys.solvers.fem_3d_p2_tet_thermal import (
        TetP2ThermalSpec,
        solve_fem_3d_p2_tet_thermal,
    )
    from eprjphys.solvers.ibis_tx_rx_jitter_eye_contour import (
        DualDiracJitterSpec,
        solve_ibis_jitter_eye_contour,
    )
    from eprjphys.solvers.pdn_target_impedance_decap_ga_opt import (
        PdnDecapOptSpec,
        solve_pdn_decap_target_opt,
    )
    from eprjphys.solvers.thermal_3d_radiation_view_factor_enclosure import (
        EnclosureRadiositySpec,
        solve_enclosure_radiosity_3d,
    )

    _run(
        "02_07_tet_p2_quad",
        "fem_3d_p2_tet_thermal",
        lambda: solve_fem_3d_p2_tet_thermal(TetP2ThermalSpec()),
        lambda r: (
            r["patch_err"] < 1e-12 and r["res_rel"] < 1e-12,
            f"patch={r['patch_err']:.2e}, nd={r['n_nodes']}",
        ),
    )
    _run(
        "04_leontovich_wr90",
        "em_2d_skin_surface_impedance_leontovich",
        lambda: solve_leontovich_wr90_attenuation(LeontovichWr90Spec()),
        lambda r: (
            r["rel_err"] < 1e-3 and r["identity_err"] < 1e-14,
            f"a={r['alpha_num_db_m']:.3f}dB/m, err={r['rel_err']:.1e}",
        ),
    )
    _run(
        "07_rad_enclosure_3d",
        "thermal_3d_radiation_view_factor_enclosure",
        lambda: solve_enclosure_radiosity_3d(EnclosureRadiositySpec()),
        lambda r: (
            r["closure_err"] < 1e-13 and r["recip_err"] < 1e-14 and r["net_rad_err"] < 1e-12,
            f"Q={r['q_faces_w'][0]:.2f}W, err={r['net_rad_err']:.1e}",
        ),
    )
    _run(
        "05_dual_dirac_jitter",
        "ibis_tx_rx_jitter_eye_contour",
        lambda: solve_ibis_jitter_eye_contour(DualDiracJitterSpec()),
        lambda r: (
            r["q_1e12_ber_err_rel"] < 1e-3 and 0.0 < r["eye_width_ui"] < 1.0,
            f"EW={r['eye_width_ui']:.3f}UI, RJ={r['rj_eff_ps']:.2f}ps",
        ),
    )
    _run(
        "pdn_decap_target_opt",
        "pdn_target_impedance_decap_ga_opt",
        lambda: solve_pdn_decap_target_opt(PdnDecapOptSpec()),
        lambda r: (
            r["passive"] and r["z_final_mohm"] < r["z_init_mohm"],
            f"Zpk={r['z_final_mohm']:.1f}mOhm, n={r['total_caps']}",
        ),
    )

    from eprjphys.solvers.em_2d_microstrip_coupled_fdm_full import (
        CoupledMicrostripFdmSpec,
        solve_coupled_microstrip_fdm,
    )
    from eprjphys.solvers.mechanics_pcb_drop_shock_modal import (
        DropShockModalSpec,
        solve_pcb_drop_shock_modal,
    )
    from eprjphys.solvers.power_llc_resonant_fha_thermal import (
        LlcFhaSpec,
        solve_llc_resonant_fha,
    )
    from eprjphys.solvers.thermal_2d_adjoint_shape_sensitivity import (
        AdjointThermal2DSpec as ShapeAdjoint2DSpec,
    )
    from eprjphys.solvers.thermal_2d_adjoint_shape_sensitivity import (
        solve_thermal_2d_adjoint_sens,
    )
    from eprjphys.solvers.thermal_3d_amg_coarse_grid_twolevel import (
        TwoLevelThermal3DSpec,
        solve_twolevel_mg_3d_thermal,
    )

    _run(
        "07_adjoint_sens_2d",
        "thermal_2d_adjoint_shape_sensitivity",
        lambda: solve_thermal_2d_adjoint_sens(ShapeAdjoint2DSpec()),
        lambda r: (
            r["max_fd_err_rel"] < 1e-6 and r["all_nonpositive"],
            f"fd_err={r['max_fd_err_rel']:.2e}",
        ),
    )
    _run(
        "em_fdm_coupled_ms",
        "em_2d_microstrip_coupled_fdm_full",
        lambda: solve_coupled_microstrip_fdm(CoupledMicrostripFdmSpec()),
        lambda r: (
            0.0 < r["z_odd_ohm"] < r["z_even_ohm"]
            and r["max_gauss_err"] < 1e-11
            and r["air_duality_err"] < 1e-12,
            f"Zdiff={r['z_diff_ohm']:.1f}Ohm, g={r['max_gauss_err']:.1e}",
        ),
    )
    _run(
        "power_llc_fha_zvs",
        "power_llc_resonant_fha_thermal",
        lambda: solve_llc_resonant_fha(LlcFhaSpec()),
        lambda r: (
            r["res_err"] < 1e-14 and r["power_err_rel"] < 1e-13 and r["zvs_ok"],
            f"M={r['gain_op']:.3f}, ph={r['z_in_phase_deg']:.1f}deg",
        ),
    )
    _run(
        "mech_drop_shock_b111",
        "mechanics_pcb_drop_shock_modal",
        lambda: solve_pcb_drop_shock_modal(DropShockModalSpec()),
        lambda r: (
            r["max_energy_err_rel"] < 1e-10 and r["max_deflection_mm"] > 0.0,
            f"w={r['max_deflection_mm']:.2f}mm, E={r['max_energy_err_rel']:.1e}",
        ),
    )
    _run(
        "02_07_twolevel_mg_3d",
        "thermal_3d_amg_coarse_grid_twolevel",
        lambda: solve_twolevel_mg_3d_thermal(TwoLevelThermal3DSpec()),
        lambda r: (
            r["final_res_rel"] <= 1e-12 and r["avg_contraction"] < 0.35,
            f"cyc={r['cycles']}, rho={r['avg_contraction']:.3f}",
        ),
    )

    from eprjphys.solvers.conductive_2d_current_crowding_corner import (
        CopperBendSpec,
        solve_copper_bend_crowding,
    )
    from eprjphys.solvers.em_2d_dielectric_loss_tangent_disp import (
        DjordjevicSarkarSpec,
        solve_djordjevic_sarkar_dispersion,
    )
    from eprjphys.solvers.power_battery_ccm_ecm_thevenin import (
        BatteryEcmThermalSpec,
        solve_battery_ecm_thermal,
    )
    from eprjphys.solvers.si_s_param_mixed_mode_balun import (
        BalunMixedModeSpec,
        solve_balun_mixed_mode,
    )
    from eprjphys.solvers.thermal_3d_nonlinear_k_kirchhoff import (
        KirchhoffNonlinearSpec,
        solve_kirchhoff_nonlinear_thermal,
    )

    _run(
        "07_kirchhoff_nonlinear_k",
        "thermal_3d_nonlinear_k_kirchhoff",
        lambda: solve_kirchhoff_nonlinear_thermal(KirchhoffNonlinearSpec()),
        lambda r: (
            r["flux_err_rel"] < 1e-12 and r["max_t_err_k"] < 0.2,
            f"Terr={r['max_t_err_k']:.3f}K, f={r['flux_err_rel']:.1e}",
        ),
    )
    _run(
        "em_djordjevic_sarkar",
        "em_2d_dielectric_loss_tangent_disp",
        lambda: solve_djordjevic_sarkar_dispersion(DjordjevicSarkarSpec()),
        lambda r: (
            r["dc_err"] < 1e-13 and r["passive_loss"] and r["monotone_alpha"],
            f"a40G={r['alpha_fmax_db_m']:.1f}dB/m, fit={r['eps_ref_fit_err']:.1e}",
        ),
    )
    _run(
        "06_copper_bend_crowding",
        "conductive_2d_current_crowding_corner",
        lambda: solve_copper_bend_crowding(CopperBendSpec()),
        lambda r: (
            r["max_kcl_err"] < 1e-12 and r["crowding_miter"] < r["crowding_sharp"],
            f"{r['crowding_sharp']:.2f}->{r['crowding_miter']:.2f}x",
        ),
    )
    _run(
        "power_battery_2rc_ecm",
        "power_battery_ccm_ecm_thevenin",
        lambda: solve_battery_ecm_thermal(BatteryEcmThermalSpec()),
        lambda r: (
            r["soc_err"] < 1e-14 and r["thermal_err_rel"] < 1e-12,
            f"T={r['t_end_c']:.1f}C, E={r['thermal_err_rel']:.1e}",
        ),
    )
    _run(
        "05_balun_mixed_mode",
        "si_s_param_mixed_mode_balun",
        lambda: solve_balun_mixed_mode(BalunMixedModeSpec()),
        lambda r: (
            r["unitarity_err"] < 1e-14 and r["recip_err"] < 1e-14 and r["ideal_scd"] < 1e-14,
            f"CMRR={r['cmrr_db']:.1f}dB, u={r['unitarity_err']:.1e}",
        ),
    )

    from eprjphys.solvers.em_2d_via_antipad_cap_axi import (
        ViaAntipadCapSpec,
        solve_via_antipad_cap,
    )
    from eprjphys.solvers.mechanics_clpt_laminate_cte_warp import (
        ClptWarpSpec,
        solve_clpt_laminate_warp,
    )
    from eprjphys.solvers.power_mosfet_gate_miller_switch import (
        MosfetMillerSwitchSpec,
        solve_mosfet_miller_turn_on,
    )
    from eprjphys.solvers.si_eye_diagram_isi_bathtub import (
        IsiPmfEyeSpec,
        solve_isi_pmf_eye,
    )
    from eprjphys.solvers.thermal_2d_fin_array_conjugate import (
        HeatsinkFinSpec,
        solve_heatsink_fin_fvm,
    )

    _run(
        "07_heatsink_fin_fvm",
        "thermal_2d_fin_array_conjugate",
        lambda: solve_heatsink_fin_fvm(HeatsinkFinSpec()),
        lambda r: (
            r["bal_err_rel"] < 1e-12 and r["eta_err_rel"] < 0.002,
            f"eta={r['eta_num']:.3f}, err={r['eta_err_rel']:.1e}",
        ),
    )
    _run(
        "06_via_antipad_cap",
        "em_2d_via_antipad_cap_axi",
        lambda: solve_via_antipad_cap(ViaAntipadCapSpec()),
        lambda r: (
            r["add_err"] < 1e-15 and r["monotone"],
            f"C={r['c_via_pf']:.3f}pF, Z={r['z_via_ohm']:.1f}Ohm",
        ),
    )
    _run(
        "power_mosfet_miller",
        "power_mosfet_gate_miller_switch",
        lambda: solve_mosfet_miller_turn_on(MosfetMillerSwitchSpec()),
        lambda r: (
            r["q_ledger_err"] < 1e-14 and r["energy_err_rel"] < 1e-14,
            f"Eon={r['e_on_uj']:.1f}uJ, Q={r['q_ledger_err']:.1e}",
        ),
    )
    _run(
        "mech_clpt_laminate_warp",
        "mechanics_clpt_laminate_cte_warp",
        lambda: solve_clpt_laminate_warp(ClptWarpSpec()),
        lambda r: (
            r["spd_ok"] and r["bow_sym_mm"] < 1e-10 and r["bow_asym_mm"] > 0.01,
            f"bow={r['bow_asym_mm']:.3f}mm, sym={r['bow_sym_mm']:.1e}",
        ),
    )
    _run(
        "05_isi_pmf_eye",
        "si_eye_diagram_isi_bathtub",
        lambda: solve_isi_pmf_eye(IsiPmfEyeSpec()),
        lambda r: (
            r["pmf_sum_err"] < 1e-15 and r["support_err"] < 1e-15,
            f"pda={r['eye_pda_mv']:.0f}mV, 99={r['eye_stat_99_mv']:.0f}mV",
        ),
    )

    from eprjphys.solvers.ac_via_skin_proximity_3d_peec import (
        CylindricalViaBesselSpec,
        solve_via_bessel_internal_impedance,
    )
    from eprjphys.solvers.copper_pulse_2d_fusing_melting_fvm import (
        CopperPulseNeckMeltSpec,
        solve_copper_pulse_neck_melt,
    )
    from eprjphys.solvers.ibis_diff_pair_skew_eye_sim import (
        IbisDiffSkewSpec,
        solve_ibis_diff_skew,
    )
    from eprjphys.solvers.step_contact_bolted_pressure_map import (
        BoltedPressureMapSpec,
        solve_bolted_pressure_map_3d,
    )
    from eprjphys.solvers.thermal_3d_nonlinear_silicon_k_fvm import (
        SiliconDieNonlinearSpec,
        solve_silicon_die_nonlinear_fvm,
    )

    _run(
        "01_07_si_die_nl_k",
        "thermal_3d_nonlinear_silicon_k_fvm",
        lambda: solve_silicon_die_nonlinear_fvm(SiliconDieNonlinearSpec()),
        lambda r: (
            r["flux_err_rel"] < 1e-12 and r["nonlinear_penalty_k"] > 0.0,
            f"+{r['nonlinear_penalty_k']:.2f}K, f={r['flux_err_rel']:.1e}",
        ),
    )
    _run(
        "04_06_via_bessel_skin",
        "ac_via_skin_proximity_3d_peec",
        lambda: solve_via_bessel_internal_impedance(CylindricalViaBesselSpec()),
        lambda r: (
            r["dc_r_err"] < 1e-5 and r["dc_l_err"] < 1e-4 and r["hf_asym_err"] < 0.02,
            f"Rac/Rdc={r['r_ac_over_r_dc']:.1f}, hf={r['hf_asym_err']:.1e}",
        ),
    )
    _run(
        "03_copper_neck_melt",
        "copper_pulse_2d_fusing_melting_fvm",
        lambda: solve_copper_pulse_neck_melt(CopperPulseNeckMeltSpec()),
        lambda r: (
            r["energy_err_rel"] < 1e-12 and r["peak_at_neck"],
            f"Tpk={r['t_peak_c']:.1f}C, E={r['energy_err_rel']:.1e}",
        ),
    )
    _run(
        "05_ibis_diff_skew",
        "ibis_diff_pair_skew_eye_sim",
        lambda: solve_ibis_diff_skew(IbisDiffSkewSpec()),
        lambda r: (
            r["max_kcl_err_a"] < 1e-13
            and r["cm_spike_zero_skew_mv"] < 1e-11
            and r["cm_spike_skewed_mv"] > 10.0,
            f"Vcm={r['cm_spike_skewed_mv']:.1f}mV, kcl={r['max_kcl_err_a']:.1e}",
        ),
    )
    _run(
        "08_bolted_pressure_3d",
        "step_contact_bolted_pressure_map",
        lambda: solve_bolted_pressure_map_3d(BoltedPressureMapSpec()),
        lambda r: (
            r["max_flux_err_rel"] < 1e-12 and r["torque_benefit_k"] > 0.0,
            f"-{r['torque_benefit_k']:.1f}K, f={r['max_flux_err_rel']:.1e}",
        ),
    )

    from eprjphys.solvers.em_2d_microstrip_bend_discontinuity import (
        MicrostripBendSpec,
        solve_microstrip_bend_discontinuity,
    )
    from eprjphys.solvers.pdn_plane_cavity_green_2d import (
        PlaneCavityGreenSpec,
        solve_pdn_plane_cavity_green,
    )
    from eprjphys.solvers.power_flyback_dcm_ccm_loss import (
        FlybackDcmSpec,
        solve_flyback_dcm_ledger,
    )
    from eprjphys.solvers.reliability_electromigration_blech import (
        BlechEmSpec,
        solve_blech_electromigration,
    )
    from eprjphys.solvers.thermal_3d_mor_balanced_truncation import (
        BalancedMorSpec,
        solve_thermal_balanced_truncation,
    )

    _run(
        "01_balanced_trunc_mor",
        "thermal_3d_mor_balanced_truncation",
        lambda: solve_thermal_balanced_truncation(BalancedMorSpec()),
        lambda r: (
            r["sym_err"] < 1e-12 and r["bound_ok"],
            f"err={r['max_hinf_err']:.2e}<={r['hsv_bound']:.2e}",
        ),
    )
    _run(
        "em_microstrip_bend_rl",
        "em_2d_microstrip_bend_discontinuity",
        lambda: solve_microstrip_bend_discontinuity(MicrostripBendSpec()),
        lambda r: (
            r["max_sv"] <= 1.0 + 1e-12
            and r["max_recip_err"] < 1e-14
            and r["s11_miter_db"] < r["s11_sharp_db"],
            f"dRL={r['rl_improvement_db']:.1f}dB, sv={r['max_sv']:.4f}",
        ),
    )
    _run(
        "pdn_plane_cavity_green",
        "pdn_plane_cavity_green_2d",
        lambda: solve_pdn_plane_cavity_green(PlaneCavityGreenSpec()),
        lambda r: (
            r["passive"] and r["max_recip_err"] < 1e-14,
            f"maxZ={r['max_abs_z11_ohm']:.1f}Ohm, rec={r['max_recip_err']:.1e}",
        ),
    )
    _run(
        "power_flyback_dcm",
        "power_flyback_dcm_ccm_loss",
        lambda: solve_flyback_dcm_ledger(FlybackDcmSpec()),
        lambda r: (
            r["dcm_ok"] and r["vs_err_rel"] < 1e-14 and r["ledger_err_rel"] < 1e-13,
            f"eta={r['efficiency_pct']:.1f}%, vs={r['vs_err_rel']:.1e}",
        ),
    )
    _run(
        "rel_blech_em",
        "reliability_electromigration_blech",
        lambda: solve_blech_electromigration(BlechEmSpec()),
        lambda r: (
            r["identity_err"] < 1e-14 and r["jl_crit_a_cm"] > 0.0,
            f"jL={r['jl_product_a_cm']:.0f}/{r['jl_crit_a_cm']:.0f}",
        ),
    )

    from eprjphys.solvers.copper_pulse_ipc2152_derating import (
        Ipc2152AmpacitySpec,
        solve_ipc2152_ampacity,
    )
    from eprjphys.solvers.em_2d_shielded_stripline_fvm import (
        ShieldedStriplineFvmSpec,
        solve_shielded_stripline_fvm,
    )
    from eprjphys.solvers.ibis_rx_ctle_boost_eq import (
        CtleSpec,
        solve_rx_ctle_boost,
    )
    from eprjphys.solvers.thermal_2d_biot_lumped_validity import (
        BiotValiditySpec,
        solve_biot_lumped_validity,
    )
    from eprjphys.solvers.thermal_3d_via_farm_homogenize import (
        ThermalViaFarmSpec,
        solve_thermal_via_farm_homog,
    )

    _run(
        "01_biot_validity",
        "thermal_2d_biot_lumped_validity",
        lambda: solve_biot_lumped_validity(BiotValiditySpec()),
        lambda r: (
            r["max_root_err"] < 1e-12
            and r["err_low_biot_pct"] < 2.0
            and r["err_high_biot_pct"] > 15.0,
            f"lo={r['err_low_biot_pct']:.2f}%, hi={r['err_high_biot_pct']:.1f}%",
        ),
    )
    _run(
        "em_fvm_stripline",
        "em_2d_shielded_stripline_fvm",
        lambda: solve_shielded_stripline_fvm(ShieldedStriplineFvmSpec()),
        lambda r: (
            r["gauss_err"] < 1e-12 and r["rel_err"] < 0.08,
            f"Z0={r['z0_num_ohm']:.1f}Ohm, g={r['gauss_err']:.1e}",
        ),
    )
    _run(
        "03_ipc2152_ampacity",
        "copper_pulse_ipc2152_derating",
        lambda: solve_ipc2152_ampacity(Ipc2152AmpacitySpec()),
        lambda r: (
            r["inv_err_rel"] < 1e-13 and r["layer_ratio_err"] < 1e-14,
            f"Iext={r['i_external_a']:.2f}A, inv={r['inv_err_rel']:.1e}",
        ),
    )
    _run(
        "05_rx_ctle_boost",
        "ibis_rx_ctle_boost_eq",
        lambda: solve_rx_ctle_boost(CtleSpec()),
        lambda r: (
            r["dc_err"] < 1e-15 and r["bibo_stable"] and r["boost_db"] > 1.0,
            f"boost={r['boost_db']:.1f}dB, dc={r['dc_err']:.1e}",
        ),
    )
    _run(
        "06_07_via_farm_homog",
        "thermal_3d_via_farm_homogenize",
        lambda: solve_thermal_via_farm_homog(ThermalViaFarmSpec()),
        lambda r: (
            r["monotone"] and r["add_err"] < 1e-14,
            f"Rth={r['r_th_0_k_w']:.0f}->{r['r_th_25_k_w']:.1f}K/W",
        ),
    )

    from eprjphys.solvers.em_2d_patch_antenna_cavity_loss import (
        PatchAntennaSpec,
        solve_patch_antenna_cavity,
    )
    from eprjphys.solvers.mechanics_pcb_thermal_via_barrel_stress import (
        ViaBarrelStressSpec,
        solve_via_barrel_z_stress,
    )
    from eprjphys.solvers.power_synchronous_boost_loss_map import (
        SyncBoostSpec,
        solve_sync_boost_ledger,
    )
    from eprjphys.solvers.si_tdr_risetime_resolution_limit import (
        TdrResolutionSpec,
        solve_tdr_risetime_resolution,
    )
    from eprjphys.solvers.thermal_3d_transient_adi_peaceman import (
        AdiPeaceman2DSpec,
        solve_adi_peaceman_2d,
    )

    _run(
        "01_adi_peaceman_2d",
        "thermal_3d_transient_adi_peaceman",
        lambda: solve_adi_peaceman_2d(AdiPeaceman2DSpec()),
        lambda r: (
            r["max_err_rel"] < 0.005 and r["monotone_decay"],
            f"err={r['max_err_rel'] * 100:.2f}%, mono={r['monotone_decay']}",
        ),
    )
    _run(
        "em_patch_antenna_q",
        "em_2d_patch_antenna_cavity_loss",
        lambda: solve_patch_antenna_cavity(PatchAntennaSpec()),
        lambda r: (
            r["freq_err_rel"] < 1e-13 and r["q_sum_err"] < 1e-14,
            f"eff={r['rad_eff_pct']:.1f}%, q={r['q_sum_err']:.1e}",
        ),
    )
    _run(
        "power_sync_boost",
        "power_synchronous_boost_loss_map",
        lambda: solve_sync_boost_ledger(SyncBoostSpec()),
        lambda r: (
            r["vs_err_rel"] < 1e-14 and r["ledger_err_rel"] < 1e-14,
            f"eta={r['efficiency_pct']:.1f}%, vs={r['vs_err_rel']:.1e}",
        ),
    )
    _run(
        "mech_via_barrel_zcte",
        "mechanics_pcb_thermal_via_barrel_stress",
        lambda: solve_via_barrel_z_stress(ViaBarrelStressSpec()),
        lambda r: (
            r["force_bal_err"] < 1e-14 and r["sigma_cu_mpa"] > 0.0,
            f"sig={r['sigma_cu_mpa']:.1f}MPa, F={r['force_bal_err']:.1e}",
        ),
    )
    _run(
        "05_tdr_risetime_res",
        "si_tdr_risetime_resolution_limit",
        lambda: solve_tdr_risetime_resolution(TdrResolutionSpec()),
        lambda r: (
            r["rt_err_ps"] < 1e-12 and r["gamma_matched"] == 0.0,
            f"dmin={r['d_min_mm']:.2f}mm, G={r['gamma_step']:.3f}",
        ),
    )

    from eprjphys.solvers.em_2d_microstrip_coupled_inductance_peec import (
        CoupledMicrostripLSpec,
        solve_coupled_microstrip_inductance,
    )
    from eprjphys.solvers.ibis_slew_rate_emi_spectrum import (
        IbisClockEmiSpec,
        solve_ibis_clock_emi_spectrum,
    )
    from eprjphys.solvers.mechanics_bga_warpage_coplanarity import (
        BgaCoplanaritySpec,
        solve_bga_warpage_coplanarity,
    )
    from eprjphys.solvers.power_buck_dcm_boundary_crit import (
        BuckDcmBoundarySpec,
        solve_buck_dcm_boundary,
    )
    from eprjphys.solvers.thermal_3d_fem_convection_robin_tet import (
        TetRobin3DSpec,
        solve_tet3d_consistent_robin,
    )

    _run(
        "07_tet3d_robin_bc",
        "thermal_3d_fem_convection_robin_tet",
        lambda: solve_tet3d_consistent_robin(TetRobin3DSpec()),
        lambda r: (
            r["max_t_err_k"] < 1e-11 and r["flux_err_rel"] < 1e-12,
            f"T={r['max_t_err_k']:.1e}K, f={r['flux_err_rel']:.1e}",
        ),
    )
    _run(
        "em_ms_inductance_peec",
        "em_2d_microstrip_coupled_inductance_peec",
        lambda: solve_coupled_microstrip_inductance(CoupledMicrostripLSpec()),
        lambda r: (
            r["sym_err"] == 0.0 and r["spd_ok"] and r["coupling_far_k"] < r["coupling_k"],
            f"L11={r['l11_nh_m']:.0f}nH/m, k={r['coupling_k']:.3f}",
        ),
    )
    _run(
        "power_buck_dcm_crit",
        "power_buck_dcm_boundary_crit",
        lambda: solve_buck_dcm_boundary(BuckDcmBoundarySpec()),
        lambda r: (
            r["i_min_err"] < 1e-14 and r["cont_err"] < 1e-14 and r["power_err_rel"] < 1e-14,
            f"Lc={r['l_crit_uh']:.2f}uH, P={r['power_err_rel']:.1e}",
        ),
    )
    _run(
        "05_ibis_emi_parseval",
        "ibis_slew_rate_emi_spectrum",
        lambda: solve_ibis_clock_emi_spectrum(IbisClockEmiSpec()),
        lambda r: (
            r["parseval_err_rel"] < 1e-4,
            f"fk={r['f_knee_mhz']:.0f}MHz, p={r['parseval_err_rel']:.1e}",
        ),
    )
    _run(
        "mech_bga_coplanarity",
        "mechanics_bga_warpage_coplanarity",
        lambda: solve_bga_warpage_coplanarity(BgaCoplanaritySpec()),
        lambda r: (
            r["matched_gap_mm"] == 0.0 and r["w_gap_mm"] > 0.0,
            f"gap={r['w_gap_mm']:.3f}mm",
        ),
    )

    from eprjphys.solvers.copper_pulse_fusing_onderdonk_exact import (
        OnderdonkExactSpec,
        solve_onderdonk_exact_vs_rk4,
    )
    from eprjphys.solvers.em_2d_slotline_waveguide_dispersion import (
        DielectricWaveguideSpec,
        solve_waveguide_vp_vg_dispersion,
    )
    from eprjphys.solvers.pdn_target_z_resonance_antires import (
        TwoCapAntiresSpec,
        solve_pdn_two_cap_antires,
    )
    from eprjphys.solvers.step_contact_tim_compress_curve import (
        TimCompressSpec,
        solve_tim_compression_curve,
    )
    from eprjphys.solvers.thermal_2d_crank_nicolson_neumann_conserv import (
        NeumannCn2DSpec,
        solve_neumann_cn_2d,
    )

    _run(
        "01_neumann_cn_conserv",
        "thermal_2d_crank_nicolson_neumann_conserv",
        lambda: solve_neumann_cn_2d(NeumannCn2DSpec()),
        lambda r: (
            r["max_energy_err_rel"] < 1e-13 and r["monotone_variance"],
            f"E={r['max_energy_err_rel']:.1e}, mono={r['monotone_variance']}",
        ),
    )
    _run(
        "em_waveguide_vp_vg",
        "em_2d_slotline_waveguide_dispersion",
        lambda: solve_waveguide_vp_vg_dispersion(DielectricWaveguideSpec()),
        lambda r: (
            r["max_identity_err"] < 1e-14 and r["sub_luminal"],
            f"fc={r['f_c_ghz']:.2f}GHz, id={r['max_identity_err']:.1e}",
        ),
    )
    _run(
        "pdn_twocap_antires",
        "pdn_target_z_resonance_antires",
        lambda: solve_pdn_two_cap_antires(TwoCapAntiresSpec()),
        lambda r: (
            r["passive"] and r["rel_err"] < 0.02,
            f"far={r['f_ar_num_mhz']:.1f}MHz, err={r['rel_err'] * 100:.2f}%",
        ),
    )
    _run(
        "03_onderdonk_exact_rk4",
        "copper_pulse_fusing_onderdonk_exact",
        lambda: solve_onderdonk_exact_vs_rk4(OnderdonkExactSpec()),
        lambda r: (
            r["t_err_rel"] < 1e-8 and r["energy_err_rel"] < 1e-13,
            f"tf={r['t_fuse_ms']:.2f}ms, E={r['energy_err_rel']:.1e}",
        ),
    )
    _run(
        "08_tim_compress_curve",
        "step_contact_tim_compress_curve",
        lambda: solve_tim_compression_curve(TimCompressSpec()),
        lambda r: (
            r["monotone"] and r["add_err"] < 1e-14,
            f"R={r['r_th_50kpa_k_w']:.1f}->{r['r_th_600kpa_k_w']:.1f}K/W",
        ),
    )

    from eprjphys.solvers.em_2d_cpw_loss_tangent_attenuation import (
        CpwLossSpec,
        solve_cpw_broadband_loss,
    )
    from eprjphys.solvers.ibis_rx_termination_odt_sweep import (
        OdtSweepSpec,
        solve_odt_termination_sweep,
    )
    from eprjphys.solvers.mechanics_pcb_natural_freq_orthotropic import (
        OrthoPlateSpec,
        solve_orthotropic_pcb_modes,
    )
    from eprjphys.solvers.power_buck_thermal_runaway_check import (
        BuckRunawaySpec,
        solve_buck_thermal_runaway,
    )
    from eprjphys.solvers.thermal_3d_transient_bdf2_hex import (
        HexBdf2Spec,
        solve_q1_hex_bdf2_transient,
    )

    _run(
        "01_07_q1_hex_bdf2",
        "thermal_3d_transient_bdf2_hex",
        lambda: solve_q1_hex_bdf2_transient(HexBdf2Spec()),
        lambda r: (
            r["ramp_err_rel"] < 1e-12 and r["energy_err_rel"] < 1e-12,
            f"ramp={r['ramp_err_rel']:.1e}, E={r['energy_err_rel']:.1e}",
        ),
    )
    _run(
        "04_cpw_broadband_loss",
        "em_2d_cpw_loss_tangent_attenuation",
        lambda: solve_cpw_broadband_loss(CpwLossSpec()),
        lambda r: (
            r["max_add_err"] < 1e-15 and r["monotone"],
            f"a40G={r['alpha_tot_fmax_db_m']:.1f}dB/m",
        ),
    )
    _run(
        "power_buck_runaway",
        "power_buck_thermal_runaway_check",
        lambda: solve_buck_thermal_runaway(BuckRunawaySpec()),
        lambda r: (
            not r["runaway_predicted"] and r["eq_err_rel"] < 1e-11,
            f"Tj={r['t_j_eq_c']:.1f}C, k={r['k_feedback']:.3f}",
        ),
    )
    _run(
        "05_rx_odt_sweep",
        "ibis_rx_termination_odt_sweep",
        lambda: solve_odt_termination_sweep(OdtSweepSpec()),
        lambda r: (
            r["gamma_matched"] == 0.0 and r["sym_err"] < 1e-15 and r["passive"],
            f"sym={r['sym_err']:.1e}, RL25={r['rl_db'][0]:.1f}dB",
        ),
    )
    _run(
        "mech_ortho_plate_f11",
        "mechanics_pcb_natural_freq_orthotropic",
        lambda: solve_orthotropic_pcb_modes(OrthoPlateSpec()),
        lambda r: (
            r["iso_err_rel"] < 1e-14 and 0.0 < r["f11_hz"] < min(r["f21_hz"], r["f12_hz"]),
            f"f11={r['f11_hz']:.1f}Hz, iso={r['iso_err_rel']:.1e}",
        ),
    )

    from eprjphys.solvers.em_2d_microstrip_roughness_snowball import (
        CopperRoughnessSpec,
        solve_copper_roughness_models,
    )
    from eprjphys.solvers.ibis_eye_ber_q_function import (
        BerQTableSpec,
        solve_ber_q_table,
    )
    from eprjphys.solvers.power_buck_output_cap_ripple import (
        BuckOutputRippleSpec,
        solve_buck_output_ripple,
    )
    from eprjphys.solvers.reliability_arrhenius_black_em import (
        ArrheniusBlackSpec,
        solve_arrhenius_black_af,
    )
    from eprjphys.solvers.thermal_3d_orthotropic_fem_tet_conv import (
        OrthoTet3DPatchSpec,
        solve_ortho_tet3d_patch,
    )

    _run(
        "07_ortho_tet3d_patch",
        "thermal_3d_orthotropic_fem_tet_conv",
        lambda: solve_ortho_tet3d_patch(OrthoTet3DPatchSpec()),
        lambda r: (
            r["patch_err_k"] < 1e-12 and r["res_rel"] < 1e-12,
            f"aniso={r['aniso_ratio']:.0f}:1, pt={r['patch_err_k']:.1e}",
        ),
    )
    _run(
        "04_roughness_huray_hj",
        "em_2d_microstrip_roughness_snowball",
        lambda: solve_copper_roughness_models(CopperRoughnessSpec()),
        lambda r: (
            r["smooth_err"] == 0.0 and 1.0 < r["k_huray_1g"] < r["k_huray_10g"],
            f"Kh={r['k_huray_10g']:.2f}, Khj={r['k_hj_10g']:.2f}",
        ),
    )
    _run(
        "power_buck_cap_ripple",
        "power_buck_output_cap_ripple",
        lambda: solve_buck_output_ripple(BuckOutputRippleSpec()),
        lambda r: (
            r["q_err_rel"] < 1e-14 and r["sup_err_rel"] < 1e-15,
            f"dV={r['dv_total_mv']:.1f}mV, q={r['q_err_rel']:.1e}",
        ),
    )
    _run(
        "05_ber_q_table_erfc",
        "ibis_eye_ber_q_function",
        lambda: solve_ber_q_table(BerQTableSpec()),
        lambda r: (
            r["max_rt_err_rel"] < 1e-11 and r["monotone"],
            f"Q12={r['q_values'][3]:.4f}, rt={r['max_rt_err_rel']:.1e}",
        ),
    )
    _run(
        "rel_arrhenius_black_af",
        "reliability_arrhenius_black_em",
        lambda: solve_arrhenius_black_af(ArrheniusBlackSpec()),
        lambda r: (
            r["refl_err"] == 0.0 and r["mult_err_rel"] < 1e-14,
            f"AF={r['af_thermal']:.1f}x, B={r['af_black_em']:.1f}x",
        ),
    )

    from eprjphys.solvers.em_2d_microstrip_effective_eps_hammerstad import (
        HammerstadMicrostripSpec,
        solve_hammerstad_microstrip,
    )
    from eprjphys.solvers.mechanics_pcb_natural_freq_cantilever import (
        CantileverPcbSpec,
        solve_pcb_cantilever_modes,
    )
    from eprjphys.solvers.power_inductor_ripple_core_steinmetz import (
        InductorRmsSteinmetzSpec,
        solve_inductor_rms_steinmetz,
    )
    from eprjphys.solvers.si_transmission_line_abcd_cascade import (
        TlineAbcdCascadeSpec,
        solve_tline_abcd_cascade,
    )
    from eprjphys.solvers.thermal_2d_steady_robin_exact_series import (
        Spreading2DRobinSpec,
        solve_spreading_2d_robin,
    )

    _run(
        "07_spreading_2d_robin",
        "thermal_2d_steady_robin_exact_series",
        lambda: solve_spreading_2d_robin(Spreading2DRobinSpec()),
        lambda r: (
            r["err_1d_k"] < 1e-11
            and r["bal_err_rel"] < 1e-12
            and r["t_localized_c"] > r["t_uniform_c"],
            f"e1d={r['err_1d_k']:.1e}K, bal={r['bal_err_rel']:.1e}",
        ),
    )
    _run(
        "04_hammerstad_ms_eps",
        "em_2d_microstrip_effective_eps_hammerstad",
        lambda: solve_hammerstad_microstrip(HammerstadMicrostripSpec()),
        lambda r: (
            r["max_air_err"] < 1e-15 and r["monotone"],
            f"Z={r['z0_values_ohm'][0]:.0f}->{r['z0_values_ohm'][-1]:.0f}Ohm,"
            f" air={r['max_air_err']:.1e}",
        ),
    )
    _run(
        "power_inductor_rms_core",
        "power_inductor_ripple_core_steinmetz",
        lambda: solve_inductor_rms_steinmetz(InductorRmsSteinmetzSpec()),
        lambda r: (
            r["rms_id_err"] < 1e-13 and r["scale_err"] < 1e-14,
            f"Irms={r['i_rms_a']:.2f}A, err={r['rms_id_err']:.1e}",
        ),
    )
    _run(
        "05_tline_abcd_cascade",
        "si_transmission_line_abcd_cascade",
        lambda: solve_tline_abcd_cascade(TlineAbcdCascadeSpec()),
        lambda r: (
            r["det_err"] < 1e-13 and r["max_sv"] <= 1.0 + 1e-12 and r["recip_err"] < 1e-14,
            f"S21={r['s21_db']:.2f}dB, det={r['det_err']:.1e}",
        ),
    )
    _run(
        "mech_cantilever_modes",
        "mechanics_pcb_natural_freq_cantilever",
        lambda: solve_pcb_cantilever_modes(CantileverPcbSpec()),
        lambda r: (
            r["max_root_res"] < 1e-12 and abs(r["ratio_f2_f1"] - 6.26689) / 6.26689 < 1e-4,
            f"f1={r['freqs_hz'][0]:.1f}Hz, r={r['ratio_f2_f1']:.4f}",
        ),
    )

    from eprjphys.solvers.conductive_3d_via_stitch_dc_resistance import (
        ViaStitchDcSpec,
        solve_via_stitch_dc_resistance,
    )
    from eprjphys.solvers.em_2d_microstrip_dispersion_kirschning import (
        KirschningDispersionSpec,
        solve_kirschning_dispersion,
    )
    from eprjphys.solvers.ibis_tx_deemphasis_preemphasis_eq import (
        TxDeemphasisSpec,
        solve_tx_deemphasis_ffe,
    )
    from eprjphys.solvers.step_contact_two_layer_tim_stack import (
        TwoLayerTimStackSpec,
        solve_two_layer_tim_stack,
    )
    from eprjphys.solvers.thermal_3d_fem_steady_aniso_pcg import (
        AnisoHexPcgSpec,
        solve_aniso_hex_pcg_patch,
    )

    _run(
        "07_aniso_hex_pcg",
        "thermal_3d_fem_steady_aniso_pcg",
        lambda: solve_aniso_hex_pcg_patch(AnisoHexPcgSpec()),
        lambda r: (
            r["patch_err_k"] < 1e-11 and r["rel_residual"] <= 1e-12,
            f"it={r['iterations']}, pt={r['patch_err_k']:.1e}K",
        ),
    )
    _run(
        "04_kirschning_disp",
        "em_2d_microstrip_dispersion_kirschning",
        lambda: solve_kirschning_dispersion(KirschningDispersionSpec()),
        lambda r: (
            r["dc_err"] < 1e-15 and r["monotone"] and r["bounded"],
            f"eps={r['eps_eff_dc']:.3f}->{r['eps_eff_fmax']:.3f}",
        ),
    )
    _run(
        "06_via_stitch_dc",
        "conductive_3d_via_stitch_dc_resistance",
        lambda: solve_via_stitch_dc_resistance(ViaStitchDcSpec()),
        lambda r: (
            r["kcl_asym_rel"] < 1e-13 and r["uni_err_rel"] < 1e-14 and r["power_err_rel"] < 1e-13,
            f"crowd={r['crowding_ratio']:.2f}x, kcl={r['kcl_asym_rel']:.1e}",
        ),
    )
    _run(
        "05_tx_deemphasis_ffe",
        "ibis_tx_deemphasis_preemphasis_eq",
        lambda: solve_tx_deemphasis_ffe(TxDeemphasisSpec()),
        lambda r: (
            r["l1_err"] < 1e-15 and r["dc_err"] < 1e-15 and r["eye_eq_mv"] > r["eye_raw_mv"],
            f"eye={r['eye_raw_mv']:.0f}->{r['eye_eq_mv']:.0f}mV",
        ),
    )
    _run(
        "08_two_layer_tim_stack",
        "step_contact_two_layer_tim_stack",
        lambda: solve_two_layer_tim_stack(TwoLayerTimStackSpec()),
        lambda r: (
            r["max_err_rel"] < 1e-13 and r["monotone"],
            f"Tj={r['t_j_clean_c']:.1f}->{r['t_j_void_c']:.1f}C",
        ),
    )

    from eprjphys.solvers.em_2d_diff_pair_skew_phase_budget import (
        DiffSkewPhaseSpec,
        solve_diff_skew_phase_budget,
    )
    from eprjphys.solvers.mechanics_pcb_thermal_bow_bimetallic import (
        TimoshenkoBowSpec,
        solve_timoshenko_pcb_bow,
    )
    from eprjphys.solvers.pdn_vrm_sense_point_ir_drop import (
        VrmSenseIrSpec,
        solve_vrm_sense_ir_drop,
    )
    from eprjphys.solvers.power_ldo_dropout_thermal_derating import (
        LdoDeratingSpec,
        solve_ldo_thermal_derating,
    )
    from eprjphys.solvers.thermal_2d_transient_theta_stability import (
        ThetaStabilitySpec,
        solve_theta_stability_2d,
    )

    _run(
        "01_theta_stability_2d",
        "thermal_2d_transient_theta_stability",
        lambda: solve_theta_stability_2d(ThetaStabilitySpec()),
        lambda r: (
            r["fe_unstable"] and r["cn_oscillates_stable"] and r["be_monotone"] and r["cn_wins"],
            f"CN={r['err_cn_small']:.1e}<BE={r['err_be_small']:.1e}",
        ),
    )
    _run(
        "05_diff_skew_phase",
        "em_2d_diff_pair_skew_phase_budget",
        lambda: solve_diff_skew_phase_budget(DiffSkewPhaseSpec()),
        lambda r: (
            r["power_sum_err"] < 1e-14 and r["ana_err"] < 1e-14 and r["zero_skew_scd21"] < 1e-14,
            f"Scd21={r['s_cd21_db']:.1f}dB, p={r['power_sum_err']:.1e}",
        ),
    )
    _run(
        "power_ldo_derating",
        "power_ldo_dropout_thermal_derating",
        lambda: solve_ldo_thermal_derating(LdoDeratingSpec()),
        lambda r: (
            r["power_err_rel"] < 1e-14 and r["thermal_err_rel"] < 1e-14,
            f"Tj={r['t_j_c']:.1f}C, Imax={r['i_max_thermal_a']:.2f}A",
        ),
    )
    _run(
        "pdn_vrm_remote_sense",
        "pdn_vrm_sense_point_ir_drop",
        lambda: solve_vrm_sense_ir_drop(VrmSenseIrSpec()),
        lambda r: (
            r["kcl_err_rel"] < 1e-12 and r["remote_reg_err_v"] < 1e-12,
            f"IR={r['ir_drop_mv']:.1f}mV, kcl={r['kcl_err_rel']:.1e}",
        ),
    )
    _run(
        "mech_timoshenko_bow",
        "mechanics_pcb_thermal_bow_bimetallic",
        lambda: solve_timoshenko_pcb_bow(TimoshenkoBowSpec()),
        lambda r: (
            r["zero_mismatch_mm"] < 1e-15 and r["linear_scale_err"] < 1e-14,
            f"bow={r['bow_mm']:.4f}mm, sc={r['linear_scale_err']:.1e}",
        ),
    )

    from eprjphys.solvers.copper_pulse_adiabatic_i2t_limit import (
        CopperAdiabaticI2tSpec,
        solve_copper_adiabatic_i2t,
    )
    from eprjphys.solvers.em_2d_microstrip_coupled_crosstalk_fext import (
        WeakCrosstalkSpec,
        solve_weak_crosstalk_coeffs,
    )
    from eprjphys.solvers.ibis_rx_dfe_one_tap_cancel import (
        RxDfeOneTapSpec,
        solve_rx_dfe_one_tap,
    )
    from eprjphys.solvers.step_contact_spread_ellipse_rth import (
        HalfSpaceSpreadingSpec,
        solve_halfspace_spreading_rth,
    )
    from eprjphys.solvers.thermal_3d_steady_orthotropic_green_point import (
        OrthoGreenCouplingSpec,
        solve_ortho_green_coupling,
    )

    _run(
        "07_ortho_green_coupling",
        "thermal_3d_steady_orthotropic_green_point",
        lambda: solve_ortho_green_coupling(OrthoGreenCouplingSpec()),
        lambda r: (
            r["sym_err"] < 1e-15 and r["sup_err"] < 1e-13 and r["scale_err"] < 1e-14,
            f"Tmax={r['t_max_c']:.1f}C, sc={r['scale_err']:.1e}",
        ),
    )
    _run(
        "04_weak_crosstalk_fext",
        "em_2d_microstrip_coupled_crosstalk_fext",
        lambda: solve_weak_crosstalk_coeffs(WeakCrosstalkSpec()),
        lambda r: (
            r["homog_fext_err"] < 1e-15 and r["zero_coup_err"] < 1e-15,
            f"Kb={r['k_b_next'] * 100:.2f}%, FEXT={r['fext_peak_ratio'] * 100:.2f}%",
        ),
    )
    _run(
        "03_copper_adiab_i2t",
        "copper_pulse_adiabatic_i2t_limit",
        lambda: solve_copper_adiabatic_i2t(CopperAdiabaticI2tSpec()),
        lambda r: (
            r["rel_err"] < 1e-14 and r["monotone"],
            f"I2t={r['i2t_melt_a2s']:.2f}A2s, e={r['rel_err']:.1e}",
        ),
    )
    _run(
        "05_rx_dfe_one_tap",
        "ibis_rx_dfe_one_tap_cancel",
        lambda: solve_rx_dfe_one_tap(RxDfeOneTapSpec()),
        lambda r: (
            r["post1_residual_mv"] < 1e-15
            and r["main_cursor_err_mv"] < 1e-15
            and r["eye_dfe_mv"] > r["eye_raw_mv"],
            f"eye={r['eye_raw_mv']:.0f}->{r['eye_dfe_mv']:.0f}mV",
        ),
    )
    _run(
        "08_halfspace_spread_rth",
        "step_contact_spread_ellipse_rth",
        lambda: solve_halfspace_spreading_rth(HalfSpaceSpreadingSpec()),
        lambda r: (
            r["scale_err"] < 1e-14 and r["ratio_err"] < 1e-14,
            f"R={r['r_isothermal_k_w']:.2f}/{r['r_isoflux_avg_k_w']:.2f}K/W",
        ),
    )

    from eprjphys.solvers.conductive_3d_fvm_aniso_via_pad_spreading import (
        ViaPadSpreadSpec,
        solve_via_pad_spreading_dc,
    )
    from eprjphys.solvers.copper_pulse_2d_adiabatic_vs_diffusive_tau import (
        PulseAdiabaticDiffSpec,
        solve_pulse_adiabatic_vs_diffusive,
    )
    from eprjphys.solvers.em_2d_fem_coax_helmholtz_te11 import (
        CoaxTe11Spec,
        solve_coax_te11_cutoff,
    )
    from eprjphys.solvers.ibis_tx_rx_bergeron_nonlinear_bounce import (
        BergeronClampSpec,
        solve_bergeron_clamp_bounce,
    )
    from eprjphys.solvers.thermal_3d_fvm_convection_conjugate_peclet import (
        PecletConvDiffSpec,
        solve_peclet_conv_diff,
    )

    _run(
        "07_peclet_upwind_stab",
        "thermal_3d_fvm_convection_conjugate_peclet",
        lambda: solve_peclet_conv_diff(PecletConvDiffSpec()),
        lambda r: (
            r["upwind_monotone"] and r["central_oscillates"] and r["max_res"] < 1e-13,
            f"Pe={r['pe_cell']:.2f}, res={r['max_res']:.1e}",
        ),
    )
    _run(
        "em_coax_te11_bessel",
        "em_2d_fem_coax_helmholtz_te11",
        lambda: solve_coax_te11_cutoff(CoaxTe11Spec()),
        lambda r: (
            r["rel_err"] < 0.005 and r["orth_err"] < 1e-13,
            f"fc={r['fc_te11_ghz']:.2f}GHz, err={r['rel_err'] * 100:.2f}%",
        ),
    )
    _run(
        "06_via_pad_spread_dc",
        "conductive_3d_fvm_aniso_via_pad_spreading",
        lambda: solve_via_pad_spreading_dc(ViaPadSpreadSpec()),
        lambda r: (
            r["max_kcl_err"] < 1e-12
            and r["scale_err"] < 1e-12
            and r["r_2oz_mohm"] < r["r_1oz_mohm"],
            f"R={r['r_1oz_mohm']:.2f}->{r['r_2oz_mohm']:.2f}mOhm",
        ),
    )
    _run(
        "03_pulse_adiab_vs_diff",
        "copper_pulse_2d_adiabatic_vs_diffusive_tau",
        lambda: solve_pulse_adiabatic_vs_diffusive(PulseAdiabaticDiffSpec()),
        lambda r: (
            r["max_energy_err_rel"] < 1e-12
            and r["short_adiab_rel"] < 0.05
            and r["long_dt_k"] < r["long_adiab_k"],
            f"sh={r['short_adiab_rel'] * 100:.1f}%, E={r['max_energy_err_rel']:.1e}",
        ),
    )
    _run(
        "05_bergeron_esd_clamp",
        "ibis_tx_rx_bergeron_nonlinear_bounce",
        lambda: solve_bergeron_clamp_bounce(BergeronClampSpec()),
        lambda r: (
            r["max_kcl_err_a"] < 1e-13
            and r["match_err_v"] < 1e-14
            and r["v_peak_clamped_v"] < r["v_peak_open_v"],
            f"Vpk={r['v_peak_open_v']:.2f}->{r['v_peak_clamped_v']:.2f}V",
        ),
    )

    from eprjphys.solvers.em_2d_stripline_offset_capacitance_fvm import (
        OffsetStriplineSpec,
        solve_offset_stripline_fvm,
    )
    from eprjphys.solvers.pdn_target_z_inductor_resonance_damping import (
        PdnDampingSpec,
        solve_pdn_resonance_damping,
    )
    from eprjphys.solvers.power_buck_snubber_rc_ringing_ode import (
        SwitchSnubberSpec,
        solve_switch_snubber_ringing,
    )
    from eprjphys.solvers.step_contact_roughness_gas_gap_hybrid import (
        HybridGapContactSpec,
        solve_hybrid_gap_contact,
    )
    from eprjphys.solvers.thermal_3d_transient_crank_nicolson_aniso import (
        AnisoCn3DSpec,
        solve_aniso_cn_3d,
    )

    _run(
        "01_07_aniso_cn_3d",
        "thermal_3d_transient_crank_nicolson_aniso",
        lambda: solve_aniso_cn_3d(AnisoCn3DSpec()),
        lambda r: (
            r["max_energy_err_rel"] < 1e-12 and 1.85 <= r["p_time"] <= 2.15,
            f"p_t={r['p_time']:.3f}, E={r['max_energy_err_rel']:.1e}",
        ),
    )
    _run(
        "em_offset_stripline_fvm",
        "em_2d_stripline_offset_capacitance_fvm",
        lambda: solve_offset_stripline_fvm(OffsetStriplineSpec()),
        lambda r: (
            r["max_gauss_err"] < 1e-11
            and r["duality_err"] < 1e-12
            and r["z0_offset_ohm"] < r["z0_centered_ohm"],
            f"Z={r['z0_centered_ohm']:.1f}->{r['z0_offset_ohm']:.1f}Ohm",
        ),
    )
    _run(
        "08_hybrid_gap_contact",
        "step_contact_roughness_gas_gap_hybrid",
        lambda: solve_hybrid_gap_contact(HybridGapContactSpec()),
        lambda r: (
            r["id_err"] < 1e-14 and r["mono_p"] and r["mono_k"],
            f"R={r['r_air_lo_k_w']:.2f}->{r['r_grease_lo_k_w']:.3f}K/W",
        ),
    )
    _run(
        "pdn_rlc_res_damping",
        "pdn_target_z_inductor_resonance_damping",
        lambda: solve_pdn_resonance_damping(PdnDampingSpec()),
        lambda r: (
            r["passive"] and r["z_pk_damped_mohm"] < r["z_pk_raw_mohm"],
            f"Z={r['z_pk_raw_mohm']:.1f}->{r['z_pk_damped_mohm']:.1f}mOhm",
        ),
    )
    _run(
        "power_sw_rc_snubber",
        "power_buck_snubber_rc_ringing_ode",
        lambda: solve_switch_snubber_ringing(SwitchSnubberSpec()),
        lambda r: (
            r["max_energy_err_rel"] < 1e-11 and r["v_pk_snub_v"] < r["v_pk_raw_v"],
            f"Vpk={r['v_pk_raw_v']:.1f}->{r['v_pk_snub_v']:.1f}V",
        ),
    )

    from eprjphys.solvers.em_2d_microstrip_coupled_even_odd_fvm import (
        EvenOddPairFvmSpec,
        solve_coupled_even_odd_fvm,
    )
    from eprjphys.solvers.fem_2d_p1_poisson_h_convergence_gci import (
        FemP1PoissonGciSpec,
        solve_fem_p1_poisson_gci,
    )
    from eprjphys.solvers.mechanics_pcb_solder_creep_garofalo_rate import (
        Sac305CreepSpec,
        solve_sac305_garofalo_creep,
    )
    from eprjphys.solvers.si_lossy_channel_pulse_step_causality import (
        CausalChannelSpec,
        solve_causal_channel_parseval,
    )
    from eprjphys.solvers.thermal_2d_fvm_via_array_effective_kz import (
        ViaUnitCellKzSpec,
        solve_via_unit_cell_kz,
    )

    _run(
        "02_p1_poisson_gci_3l",
        "fem_2d_p1_poisson_h_convergence_gci",
        lambda: solve_fem_p1_poisson_gci(FemP1PoissonGciSpec()),
        lambda r: (
            r["monotone"] and 1.85 <= r["orders"][1] <= 2.15 and r["gci_pct"] < 2.0,
            f"p={r['orders'][1]:.3f}, GCI={r['gci_pct']:.3f}%",
        ),
    )
    _run(
        "em_coupled_even_odd_fvm",
        "em_2d_microstrip_coupled_even_odd_fvm",
        lambda: solve_coupled_even_odd_fvm(EvenOddPairFvmSpec()),
        lambda r: (
            r["max_gauss_err"] < 1e-11 and 0.0 < r["z_odd_ohm"] < r["z_even_ohm"],
            f"Ze={r['z_even_ohm']:.1f}, Zo={r['z_odd_ohm']:.1f}Ohm",
        ),
    )
    _run(
        "06_07_via_unit_cell_kz",
        "thermal_2d_fvm_via_array_effective_kz",
        lambda: solve_via_unit_cell_kz(ViaUnitCellKzSpec()),
        lambda r: (
            r["flux_err_rel"] < 1e-12 and r["bounds_ok"],
            f"keff={r['k_eff_w_mk']:.2f}W/mK, f={r['flux_err_rel']:.1e}",
        ),
    )
    _run(
        "05_causal_channel_fft",
        "si_lossy_channel_pulse_step_causality",
        lambda: solve_causal_channel_parseval(CausalChannelSpec()),
        lambda r: (
            r["parseval_err"] < 1e-12 and r["precursor_ratio"] < 1e-4,
            f"pre={r['precursor_ratio']:.1e}, p={r['parseval_err']:.1e}",
        ),
    )
    _run(
        "mech_sac305_creep_rate",
        "mechanics_pcb_solder_creep_garofalo_rate",
        lambda: solve_sac305_garofalo_creep(Sac305CreepSpec()),
        lambda r: (
            r["rate_zero_s_inv"] == 0.0 and r["stress_accel"] > 1.0 and r["temp_accel"] > 1.0,
            f"AFs={r['stress_accel']:.1f}x, AFt={r['temp_accel']:.1f}x",
        ),
    )

    from eprjphys.solvers.conductive_2d_fvm_kelvin_4wire_sense import (
        KelvinShuntFvmSpec,
        solve_kelvin_4wire_shunt_fvm,
    )
    from eprjphys.solvers.em_2d_coplanar_waveguide_fvm_tem import (
        CpwgFvmSpec,
        solve_cpwg_fvm_tem,
    )
    from eprjphys.solvers.ibis_tx_rx_multitone_crosstalk_victim import (
        MultiAggressorXtSpec,
        solve_multi_aggressor_crosstalk,
    )
    from eprjphys.solvers.step_contact_transient_foster_cauer_roundtrip import (
        StepRcRoundtripSpec,
        solve_transient_foster_cauer_roundtrip,
    )
    from eprjphys.solvers.thermal_3d_steady_robin_dirichlet_mixed_fvm import (
        MixedBc3DFvmSpec,
        solve_mixed_bc_3d_fvm,
    )

    _run(
        "07_mixed_bc_3d_fvm",
        "thermal_3d_steady_robin_dirichlet_mixed_fvm",
        lambda: solve_mixed_bc_3d_fvm(MixedBc3DFvmSpec()),
        lambda r: (
            r["err_1d_k"] < 1e-11
            and r["max_energy_err_rel"] < 1e-12
            and r["t_localized_c"] > r["t_uniform_c"],
            f"e1d={r['err_1d_k']:.1e}K, E={r['max_energy_err_rel']:.1e}",
        ),
    )
    _run(
        "em_cpwg_fvm_tem",
        "em_2d_coplanar_waveguide_fvm_tem",
        lambda: solve_cpwg_fvm_tem(CpwgFvmSpec()),
        lambda r: (
            r["max_gauss_err"] < 1e-11
            and r["duality_err"] < 1e-12
            and r["z0_narrow_ohm"] < r["z0_wide_ohm"],
            f"Z={r['z0_narrow_ohm']:.1f}->{r['z0_wide_ohm']:.1f}Ohm",
        ),
    )
    _run(
        "06_kelvin_4wire_fvm",
        "conductive_2d_fvm_kelvin_4wire_sense",
        lambda: solve_kelvin_4wire_shunt_fvm(KelvinShuntFvmSpec()),
        lambda r: (
            r["kcl_err_rel"] < 1e-12
            and r["kelvin_err_rel"] < 1e-12
            and r["r_2wire_mohm"] > r["r_kelvin_mohm"],
            f"R={r['r_2wire_mohm']:.1f}/{r['r_kelvin_mohm']:.1f}mOhm",
        ),
    )
    _run(
        "05_multi_aggr_xt",
        "ibis_tx_rx_multitone_crosstalk_victim",
        lambda: solve_multi_aggressor_crosstalk(MultiAggressorXtSpec()),
        lambda r: (
            r["sup_err"] < 1e-14 and r["bound_ok"],
            f"RMS={r['v_rms_mv']:.1f}, WC={r['v_wc_mv']:.1f}mV",
        ),
    )
    _run(
        "01_08_rc_cauer_rt",
        "step_contact_transient_foster_cauer_roundtrip",
        lambda: solve_transient_foster_cauer_roundtrip(StepRcRoundtripSpec()),
        lambda r: (
            r["energy_err_rel"] < 1e-12
            and r["rel_rmse"] < 0.05
            and r["dc_err"] < 1e-9
            and r["freq_err"] < 1e-8,
            f"rmse={r['rel_rmse'] * 100:.2f}%, fc={r['freq_err']:.1e}",
        ),
    )

    n_passed = sum(1 for e in entries if e["passed"])
    return {
        "total": len(entries),
        "passed": n_passed,
        "all_passed": n_passed == len(entries),
        "entries": entries,
    }
