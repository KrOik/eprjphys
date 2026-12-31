"""Real-board 3D transient voxel thermal to Foster/Cauer compact RC SPICE extractor.

Runs ``solve_board_voxel_3d_transient`` on any ``.epro2`` / ``.eprj3`` / ``.kicad_pcb``
board or ``BoardGeometry``, fits a strictly passive Foster RC network to the transient
``Z_th(t)`` step response via NNLS, transforms it exactly to a grounded Cauer thermal
ladder via reorthogonalized Lanczos + Cholesky, and exports a SPICE ``.SUBCKT``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient
from eprjphys.solvers.multiphysics_core import PhysicsProvenance
from eprjphys.solvers.thermal_compact_rc import (
    export_thermal_spice_subckt,
    fit_foster_rc_from_step,
    foster_to_cauer_ladder,
)


def extract_board_voxel_3d_compact_rc(
    board_path: str | Path | Any,
    *,
    nx: int = 10,
    ny: int = 10,
    power_w: float = 3.0,
    t_end_s: float = 12.0,
    n_steps: int = 12,
    n_stages: int = 3,
    subckt_name: str | None = None,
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
    copper_thickness_scale: float = 1.0,
    component_powers_w: Mapping[str, float] | None = None,
    heat_sources: Sequence[Mapping[str, Any]] | None = None,
    demo_synthetic: bool | None = None,
    time_scheme: str = "backward_euler",
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    material_basis: str = "nominal_assumed",
) -> dict[str, Any]:
    """Extract a verified Foster/Cauer SPICE compact RC model from a real PCB."""
    requested_params = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "t_end_s": t_end_s,
        "n_steps": n_steps,
        "n_stages": n_stages,
        "h_conv_w_m2k": h_conv_w_m2k,
        "t_amb_c": t_amb_c,
        "time_scheme": time_scheme,
        "component_powers_w": None if component_powers_w is None else dict(component_powers_w),
        "heat_sources": None if heat_sources is None else [dict(s) for s in heat_sources],
        "demo_synthetic": demo_synthetic,
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    tr = solve_board_voxel_3d_transient(
        board_path,
        nx=nx,
        ny=ny,
        power_w=power_w,
        t_end_s=t_end_s,
        n_steps=n_steps,
        h_conv_w_m2k=h_conv_w_m2k,
        h_top_w_m2k=h_top_w_m2k,
        h_bot_w_m2k=h_bot_w_m2k,
        t_amb_c=t_amb_c,
        t_init_c=t_init_c,
        k_cu=k_cu,
        k_fr4_xy=k_fr4_xy,
        k_fr4_z=k_fr4_z,
        rho_cp_cu=rho_cp_cu,
        rho_cp_fr4=rho_cp_fr4,
        copper_thickness_scale=copper_thickness_scale,
        component_powers_w=component_powers_w,
        heat_sources=heat_sources,
        demo_synthetic=demo_synthetic,
        waveform="step",
        time_scheme=time_scheme,
        memory_budget_mb=memory_budget_mb,
        low_precision_opt_in=low_precision_opt_in,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=board_index,
        material_basis=material_basis,
    )
    name = tr["board"]
    z_curve = np.asarray(tr["z_th_curve_k_w"], dtype=np.float64)
    times_s = np.asarray(tr["times_s"], dtype=np.float64)
    if times_s.size != z_curve.size:
        times_s = np.linspace(t_end_s / max(z_curve.size, 1), t_end_s, z_curve.size)

    clean_sub = subckt_name or f"PCB_{Path(name).stem.upper()}_TH"
    pde_ok = bool(tr["provenance"]["conservation"]["passed"] and tr["converged"] and tr["monotone"])

    if float(tr["total_power_w"]) <= 0.0 or float(np.max(z_curve)) <= 0.0:
        return {
            "board": name,
            "all_passed": False,
            "transient_energy_err_rel": float(tr["energy_err_rel"]),
            "rel_rmse": 1.0,
            "foster_stages": [],
            "cauer_stages": [],
            "foster_cauer_check": {"max_freq_rel_err": 1.0, "dc_resistance_rel_err": 1.0, "r_dc_cauer_k_w": 0.0},
            "spice_subckt": "",
            "markdown": f"# 实板三维瞬态紧凑热 RC 提取：`{name}`\n\n总热功耗为 0 W，无法提取正热阻网络（**FAIL**）。",
            "warnings": [*tr.get("warnings", []), "zero_power_compact_rc_unavailable"],
            "requested_params": requested_params,
            "applied_params": dict(tr["applied_params"]),
            "case_spec": tr["case_spec"],
            "provenance": {
                **tr["provenance"],
                "confidence_level": "unverified",
                "conservation": {"passed": False, "energy_err_rel": float(tr["energy_err_rel"])},
            },
        }

    fit = fit_foster_rc_from_step(times_s, z_curve, n_stages=n_stages)
    cauer_stages, fc_check = foster_to_cauer_ladder(fit["stages"])
    spice_text = export_thermal_spice_subckt(
        cauer_stages, subckt_name=clean_sub, topology="cauer"
    )

    fit_ok = bool(fit["rel_rmse"] < 0.05)
    fc_ok = bool(
        fc_check["max_freq_rel_err"] < 1e-8 and fc_check["dc_resistance_rel_err"] < 1e-8
    )
    all_passed = pde_ok and fit_ok and fc_ok

    tag = "**PASS**" if all_passed else "**FAIL**"
    md = "\n".join(
        [
            f"# 实板三维瞬态紧凑热 RC 提取：`{name}`",
            "",
            "| 指标 | 数值 | 判据 | 状态 |",
            "| --- | --- | --- | --- |",
            (
                f"| 三维瞬态能量守恒 | `{tr['energy_err_rel']:.2e}` | `< 1e-10` | "
                f"{'**PASS**' if pde_ok else '**FAIL**'} |"
            ),
            (
                f"| Foster 阶跃拟合 RMSE | `{fit['rel_rmse'] * 100:.3f}%` | `< 5%` | "
                f"{'**PASS**' if fit_ok else '**FAIL**'} |"
            ),
            (
                f"| Cauer 频域等价误差 | `{fc_check['max_freq_rel_err']:.2e}` | `< 1e-8` | "
                f"{'**PASS**' if fc_ok else '**FAIL**'} |"
            ),
            (
                f"| 直流热阻等价误差 | `{fc_check['dc_resistance_rel_err']:.2e}` | `< 1e-8` | "
                f"{'**PASS**' if fc_ok else '**FAIL**'} |"
            ),
            (
                f"| Cauer 阶数 / 总热阻 | `{len(cauer_stages)}` / "
                f"`{fc_check['r_dc_cauer_k_w']:.3f} K/W` | — | {tag} |"
            ),
        ]
    )

    warnings = list(tr.get("warnings") or [])
    conf_level = (
        "unverified"
        if not all_passed
        else ("screen_only" if tr["source_mode"] == "demo_synthetic" or "low_precision_opt_in_applied" in warnings else "verified")
    )

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Voxel_Transient_to_Foster_Lanczos_Cauer_SPICE",
        material_basis=material_basis,
        validity_bounds=(
            f"stages={len(cauer_stages)}, rel_rmse={fit['rel_rmse']:.2e}",
            f"fc_err={fc_check['max_freq_rel_err']:.2e}",
        ),
        failure_conditions=("Fitted over [0, t_end_s] step window; extrapolate cautiously",),
        confidence_level=conf_level,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(all_passed),
        "energy_err_rel": float(tr["energy_err_rel"]),
        "rel_rmse": float(fit["rel_rmse"]),
        "max_freq_rel_err": float(fc_check["max_freq_rel_err"]),
        "dc_resistance_rel_err": float(fc_check["dc_resistance_rel_err"]),
    }

    return {
        "board": name,
        "all_passed": bool(all_passed),
        "transient_energy_err_rel": float(tr["energy_err_rel"]),
        "rel_rmse": float(fit["rel_rmse"]),
        "foster_stages": [
            {"r_k_w": st.r_k_w, "c_j_k": st.c_j_k} for st in fit["stages"]
        ],
        "cauer_stages": [
            {"c_j_k": st.c_j_k, "r_k_w": st.r_k_w} for st in cauer_stages
        ],
        "foster_cauer_check": fc_check,
        "spice_subckt": spice_text,
        "markdown": md,
        "warnings": warnings,
        "requested_params": requested_params,
        "applied_params": dict(tr["applied_params"]),
        "case_spec": tr["case_spec"],
        "provenance": prov,
    }
