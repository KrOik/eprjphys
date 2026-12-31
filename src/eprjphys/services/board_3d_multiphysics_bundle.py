"""Unified real-board 3D multiphysics bundle service (7 engines).

Runs the full verified 3D PCB analysis stack on any ``.epro2`` / ``.eprj3`` /
``.kicad_pcb`` board or ``BoardGeometry`` with zero silent overrides:
1. Steady 3D anisotropic voxel thermal FVM,
2. Transient Backward Euler / CN 3D voxel thermal FVM,
3. Coupled 3D electro-thermal voxel FVM (KCL + Joule + TCR feedback),
4. Closed-loop 3D thermal redesign advisor (2 oz copper thickness + forced air),
5. Standard Legacy VTK 3D scalar export + round-trip verification,
6. 3-level 3D voxel thermal grid-convergence (GCI) verification,
7. Transient 3D voxel to Foster/Cauer SPICE compact RC extraction.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys.services.board_thermal_redesign_advisor import run_board_thermal_redesign_advisor
from eprjphys.services.board_voxel_3d_case import (
    build_case_spec,
    normalize_copper_stackup,
    resolve_board_input,
)
from eprjphys.services.board_voxel_3d_compact_rc import extract_board_voxel_3d_compact_rc
from eprjphys.services.board_voxel_3d_electrothermal import solve_board_voxel_3d_electrothermal
from eprjphys.services.board_voxel_3d_grid_convergence import run_board_voxel_3d_grid_convergence
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient
from eprjphys.services.board_voxel_3d_vtk_export import export_board_voxel_3d_vtk


def run_board_3d_multiphysics_bundle(
    board_path: str | Path | Any,
    *,
    nx: int = 12,
    ny: int = 12,
    power_w: float = 3.0,
    current_a: float = 2.0,
    t_end_s: float = 12.0,
    n_steps: int = 12,
    t_on_s: float | None = None,
    duty_cycle: float | None = None,
    segments: Sequence[Mapping[str, Any]] | None = None,
    grids: tuple[tuple[int, int], ...] | None = None,
    h_conv_w_m2k: float = 18.0,
    h_top_w_m2k: float | None = None,
    h_bot_w_m2k: float | None = None,
    t_amb_c: float = 25.0,
    t_init_c: float | None = None,
    k_cu: float = 385.0,
    k_fr4_xy: float = 0.8,
    k_fr4_z: float = 0.35,
    rho_cp_cu: float = 3.45e6,
    rho_cp_fr4: float = 1.8e6,
    sigma_cu_s_m: float = 5.8e7,
    sigma_fr4_s_m: float = 1.0e-12,
    tcr_cu_per_k: float = 0.00393,
    t_ref_c: float = 25.0,
    copper_thickness_scale: float = 1.0,
    component_powers_w: Mapping[str, float] | None = None,
    heat_sources: Sequence[Mapping[str, Any]] | None = None,
    demo_synthetic: bool | None = None,
    ports: Sequence[Mapping[str, Any]] | None = None,
    allow_auto_ports: bool = True,
    waveform: str = "step",
    time_scheme: str = "backward_euler",
    linear_tol: float = 1e-11,
    linear_max_iter: int = 1200,
    picard_tol_k: float = 1e-4,
    max_picard: int = 20,
    picard_damping: float = 0.5,
    energy_rel_tol: float = 1e-10,
    kcl_rel_tol: float = 1e-10,
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    material_basis: str = "nominal_assumed",
) -> dict[str, Any]:
    """Execute all seven real-board 3D multiphysics engines without silent overrides."""
    board, board_meta = resolve_board_input(
        board_path,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=board_index,
    )
    cu_layers, x0, y0, lx_mm, ly_mm, _ = normalize_copper_stackup(board)
    name = board_meta["filename"]
    gci_grids = grids or (
        (max(4, nx - 4), max(4, ny - 4)),
        (nx, ny),
        (nx + 4, ny + 4),
    )
    eff_h_top = h_conv_w_m2k if h_top_w_m2k is None else h_top_w_m2k
    eff_h_bot = h_conv_w_m2k if h_bot_w_m2k is None else h_bot_w_m2k
    eff_t_init = t_amb_c if t_init_c is None else t_init_c

    requested_params = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "current_a": current_a,
        "t_end_s": t_end_s,
        "n_steps": n_steps,
        "t_on_s": t_on_s,
        "duty_cycle": duty_cycle,
        "segments": None if segments is None else [dict(s) for s in segments],
        "grids": [list(g) for g in gci_grids],
        "h_conv_w_m2k": h_conv_w_m2k,
        "h_top_w_m2k": eff_h_top,
        "h_bot_w_m2k": eff_h_bot,
        "t_amb_c": t_amb_c,
        "t_init_c": eff_t_init,
        "k_cu": k_cu,
        "k_fr4_xy": k_fr4_xy,
        "k_fr4_z": k_fr4_z,
        "rho_cp_cu": rho_cp_cu,
        "rho_cp_fr4": rho_cp_fr4,
        "sigma_cu_s_m": sigma_cu_s_m,
        "sigma_fr4_s_m": sigma_fr4_s_m,
        "tcr_cu_per_k": tcr_cu_per_k,
        "t_ref_c": t_ref_c,
        "copper_thickness_scale": copper_thickness_scale,
        "component_powers_w": None if component_powers_w is None else dict(component_powers_w),
        "heat_sources": None if heat_sources is None else [dict(s) for s in heat_sources],
        "demo_synthetic": demo_synthetic,
        "ports": None if ports is None else [dict(p) for p in ports],
        "allow_auto_ports": bool(allow_auto_ports),
        "waveform": waveform,
        "time_scheme": time_scheme,
        "linear_tol": linear_tol,
        "linear_max_iter": linear_max_iter,
        "picard_tol_k": picard_tol_k,
        "max_picard": max_picard,
        "picard_damping": picard_damping,
        "energy_rel_tol": energy_rel_tol,
        "kcl_rel_tol": kcl_rel_tol,
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    shared_thermal_kw: dict[str, Any] = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "h_conv_w_m2k": h_conv_w_m2k,
        "h_top_w_m2k": eff_h_top,
        "h_bot_w_m2k": eff_h_bot,
        "t_amb_c": t_amb_c,
        "k_cu": k_cu,
        "k_fr4_xy": k_fr4_xy,
        "k_fr4_z": k_fr4_z,
        "copper_thickness_scale": copper_thickness_scale,
        "component_powers_w": component_powers_w,
        "heat_sources": heat_sources,
        "demo_synthetic": demo_synthetic,
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": low_precision_opt_in,
        "board_sha256": board_meta["file_sha256"],
        "board_filename": name,
        "board_index": board_index,
        "material_basis": material_basis,
    }

    steady = solve_board_voxel_3d_thermal(
        board,
        linear_tol=linear_tol,
        linear_max_iter=linear_max_iter,
        energy_rel_tol=energy_rel_tol,
        **shared_thermal_kw,
    )
    trans = solve_board_voxel_3d_transient(
        board,
        t_end_s=t_end_s,
        n_steps=n_steps,
        t_init_c=eff_t_init,
        rho_cp_cu=rho_cp_cu,
        rho_cp_fr4=rho_cp_fr4,
        waveform=waveform,
        duty_cycle=duty_cycle,
        t_on_s=t_on_s,
        segments=segments,
        time_scheme=time_scheme,
        linear_tol=linear_tol,
        linear_max_iter=linear_max_iter,
        energy_rel_tol=energy_rel_tol,
        **shared_thermal_kw,
    )
    et = solve_board_voxel_3d_electrothermal(
        board,
        nx=nx,
        ny=ny,
        current_a=current_a,
        h_conv_w_m2k=h_conv_w_m2k,
        h_top_w_m2k=eff_h_top,
        h_bot_w_m2k=eff_h_bot,
        t_amb_c=t_amb_c,
        t_ref_c=t_ref_c,
        tcr_cu_per_k=tcr_cu_per_k,
        k_cu=k_cu,
        k_fr4_xy=k_fr4_xy,
        k_fr4_z=k_fr4_z,
        sigma_cu_s_m=sigma_cu_s_m,
        sigma_fr4_s_m=sigma_fr4_s_m,
        copper_thickness_scale=copper_thickness_scale,
        component_powers_w=component_powers_w,
        heat_sources=heat_sources,
        demo_synthetic=bool(demo_synthetic) if demo_synthetic is not None else False,
        ports=ports,
        allow_auto_ports=allow_auto_ports,
        max_picard=max_picard,
        tol_t_k=picard_tol_k,
        picard_damping=picard_damping,
        linear_tol=min(linear_tol, 1e-12) if linear_tol > 0 else 1e-12,
        linear_max_iter=linear_max_iter,
        energy_rel_tol=energy_rel_tol,
        kcl_rel_tol=kcl_rel_tol,
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        board_sha256=board_meta["file_sha256"],
        board_filename=name,
        board_index=board_index,
        material_basis=material_basis,
    )
    redesign = run_board_thermal_redesign_advisor(
        board,
        nx=nx,
        ny=ny,
        power_w=power_w,
        h_base_w_m2k=h_conv_w_m2k,
        h_top_w_m2k=eff_h_top,
        h_bot_w_m2k=eff_h_bot,
        t_amb_c=t_amb_c,
        k_cu=k_cu,
        k_fr4_xy=k_fr4_xy,
        k_fr4_z=k_fr4_z,
        component_powers_w=component_powers_w,
        heat_sources=heat_sources,
        demo_synthetic=demo_synthetic,
        linear_tol=linear_tol,
        linear_max_iter=linear_max_iter,
        energy_rel_tol=energy_rel_tol,
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        board_sha256=board_meta["file_sha256"],
        board_filename=name,
        board_index=board_index,
        material_basis=material_basis,
    )
    vtk = export_board_voxel_3d_vtk(board, **shared_thermal_kw)
    gci = run_board_voxel_3d_grid_convergence(
        board,
        grids=gci_grids,
        power_w=power_w,
        h_conv_w_m2k=h_conv_w_m2k,
        h_top_w_m2k=eff_h_top,
        h_bot_w_m2k=eff_h_bot,
        t_amb_c=t_amb_c,
        k_cu=k_cu,
        k_fr4_xy=k_fr4_xy,
        k_fr4_z=k_fr4_z,
        copper_thickness_scale=copper_thickness_scale,
        component_powers_w=component_powers_w,
        heat_sources=heat_sources,
        demo_synthetic=demo_synthetic,
        energy_rel_tol=energy_rel_tol,
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        board_sha256=board_meta["file_sha256"],
        board_filename=name,
        board_index=board_index,
        material_basis=material_basis,
    )
    rc = extract_board_voxel_3d_compact_rc(
        board,
        t_end_s=t_end_s,
        n_steps=n_steps,
        n_stages=3,
        t_init_c=eff_t_init,
        rho_cp_cu=rho_cp_cu,
        rho_cp_fr4=rho_cp_fr4,
        time_scheme=time_scheme,
        **shared_thermal_kw,
    )

    st_ok = bool(steady["provenance"]["conservation"]["passed"] and steady["converged"])
    tr_ok = bool(trans["provenance"]["conservation"]["passed"] and trans["converged"])
    et_ok = bool(et["provenance"]["conservation"]["passed"] and et["converged"])
    rd_ok = bool(redesign["all_conservation_passed"])
    vk_ok = bool(vtk["provenance"]["conservation"]["passed"] and vtk["converged"])
    gci_ok = bool(gci["all_conservation_passed"])
    rc_ok = bool(rc["all_passed"])
    all_passed = all((st_ok, tr_ok, et_ok, rd_ok, vk_ok, gci_ok, rc_ok))

    bundle_case_spec = build_case_spec(
        workflow="bundle3d",
        board=board,
        board_meta=board_meta,
        cu_layers=cu_layers,
        x0=x0,
        y0=y0,
        lx_mm=lx_mm,
        ly_mm=ly_mm,
        nx=steady["applied_params"]["nx"],
        ny=steady["applied_params"]["ny"],
        nz=steady["applied_params"]["nz"],
        heat_sources=steady["heat_sources"],
        current_a=et["current_a"],
        port_mode=et["port_mode"],
        ports=et["ports"],
        t_amb_c=t_amb_c,
        t_init_c=eff_t_init,
        h_top_w_m2k=eff_h_top,
        h_bot_w_m2k=eff_h_bot,
        k_cu=k_cu,
        k_fr4_xy=k_fr4_xy,
        k_fr4_z=k_fr4_z,
        rho_cp_cu=rho_cp_cu,
        rho_cp_fr4=rho_cp_fr4,
        sigma_cu_s_m=sigma_cu_s_m,
        sigma_fr4_s_m=sigma_fr4_s_m,
        tcr_cu_per_k=tcr_cu_per_k,
        t_ref_c=t_ref_c,
        copper_thickness_scale=copper_thickness_scale,
        material_basis=material_basis,
        waveform_kind=trans["waveform"],
        t_end_s=trans["applied_params"]["t_end_s"],
        n_steps=trans["applied_params"]["n_steps"],
        t_on_s=t_on_s,
        duty_cycle=duty_cycle,
        segments=None if segments is None else [dict(s) for s in segments],
        time_scheme=trans["time_scheme"],
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        linear_tol=linear_tol,
        linear_max_iter=linear_max_iter,
        picard_tol_k=picard_tol_k,
        max_picard=max_picard,
        picard_damping=picard_damping,
        energy_rel_tol=energy_rel_tol,
        kcl_rel_tol=kcl_rel_tol,
    ).to_dict()

    applied_params = {
        "nx": steady["applied_params"]["nx"],
        "ny": steady["applied_params"]["ny"],
        "nz": steady["applied_params"]["nz"],
        "total_power_w": steady["total_power_w"],
        "current_a": et["current_a"],
        "t_end_s": trans["applied_params"]["t_end_s"],
        "n_steps": trans["applied_params"]["n_steps"],
        "t_on_s": t_on_s,
        "duty_cycle": duty_cycle,
        "waveform": trans["waveform"],
        "time_scheme": trans["time_scheme"],
        "h_top_w_m2k": eff_h_top,
        "h_bot_w_m2k": eff_h_bot,
        "t_amb_c": t_amb_c,
        "t_init_c": eff_t_init,
        "grids": gci["applied_params"]["grids"],
        "source_mode": steady["source_mode"],
        "port_mode": et["port_mode"],
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    warnings = list(
        dict.fromkeys(
            [
                *(steady.get("warnings") or []),
                *(trans.get("warnings") or []),
                *(et.get("warnings") or []),
                *(gci.get("warnings") or []),
            ]
        )
    )

    def _tag(ok: bool) -> str:
        return "**PASS**" if ok else "**FAIL**"

    gci_label = (
        f"GCI={gci['gci_fine_pct']:.2f}%"
        if gci["gci_fine_pct"] is not None
        else f"GCI=N/A ({gci['convergence_regime']})"
    )

    md = "\n".join(
        [
            f"# 实板三维多物理场联合报告（7 引擎）：`{name}`",
            "",
            "| 引擎 | 关键指标 | 守恒/等价误差 | 状态 |",
            "| --- | --- | --- | --- |",
            (
                f"| 稳态体素热 | `Tmax={steady['t_max_voxel_c']:.1f} C`, "
                f"`cu={steady['cu_voxel_fraction']*100:.1f}%` | "
                f"`E={steady['energy_err_rel']:.1e}` | {_tag(st_ok)} |"
            ),
            (
                f"| 瞬态体素热 | `Tend={trans['t_end_max_c']:.1f} C`, "
                f"`monotone={trans['monotone']}` | "
                f"`E={trans['energy_err_rel']:.1e}` | {_tag(tr_ok)} |"
            ),
            (
                f"| 三维电热耦合 | `Tpk={et['t_max_c']:.1f} C`, "
                f"`R={et['r_hot_ohm']*1e3:.2f} mOhm` | "
                f"`KCL={et['kcl_err_rel']:.1e}` | {_tag(et_ok)} |"
            ),
            (
                f"| 热改版闭环 | `best={redesign['recommended_action']}` "
                f"(`-{redesign['max_reduction_k']:.1f} K`) | "
                f"`E={redesign['baseline_energy_err_rel']:.1e}` | {_tag(rd_ok)} |"
            ),
            (
                f"| VTK 导出 | `{vtk['vtk_bytes']} B`, "
                f"`{len(vtk['layer_slices'])} layers` | "
                f"`rt={vtk['vtk_roundtrip_err_k']:.1e} K` | {_tag(vk_ok)} |"
            ),
            (
                f"| 三级网格 GCI | `levels={len(gci['levels'])}`, "
                f"`{gci_label}` | "
                f"`E={gci['max_energy_err_rel']:.1e}` | {_tag(gci_ok)} |"
            ),
            (
                f"| 紧凑热 RC (SPICE) | `{len(rc['cauer_stages'])} stages`, "
                f"`rmse={rc['rel_rmse']*100:.2f}%` | "
                f"`fc={rc['foster_cauer_check']['max_freq_rel_err']:.1e}` | {_tag(rc_ok)} |"
            ),
        ]
    )
    return {
        "board": name,
        "all_passed": all_passed,
        "warnings": warnings,
        "requested_params": requested_params,
        "applied_params": applied_params,
        "case_spec": bundle_case_spec,
        "steady": steady,
        "transient": trans,
        "electrothermal": et,
        "redesign": redesign,
        "vtk_summary": {k: v for k, v in vtk.items() if k != "vtk_text"},
        "gci": gci,
        "compact_rc_summary": {k: v for k, v in rc.items() if k != "spice_subckt"},
        "markdown": md,
    }
