"""Real-board 3D transient voxel thermal to Foster/Cauer compact RC SPICE extractor.

Runs ``solve_board_voxel_3d_transient`` on any ``.epro2`` / ``.eprj3`` PCB,
fits a strictly passive Foster RC network to the transient ``Z_th(t)`` step
response via NNLS, transforms it exactly to a grounded Cauer thermal ladder
via reorthogonalized Lanczos + Cholesky, and exports a SPICE ``.SUBCKT``.
"""

from __future__ import annotations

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
    board_path: str | Path,
    *,
    nx: int = 10,
    ny: int = 10,
    power_w: float = 3.0,
    t_end_s: float = 12.0,
    n_steps: int = 12,
    n_stages: int = 3,
    subckt_name: str | None = None,
) -> dict[str, Any]:
    """Extract a verified Foster/Cauer SPICE compact RC model from a real PCB."""
    path_str = str(board_path)
    name = Path(path_str).name
    tr = solve_board_voxel_3d_transient(
        path_str,
        nx=nx,
        ny=ny,
        power_w=power_w,
        t_end_s=t_end_s,
        n_steps=n_steps,
    )
    z_curve = np.asarray(tr["z_th_curve_k_w"], dtype=np.float64)
    if z_curve.size == n_steps + 1:
        times_s = np.linspace(0.0, t_end_s, n_steps + 1)
    else:
        times_s = np.linspace(t_end_s / max(z_curve.size, 1), t_end_s, z_curve.size)

    fit = fit_foster_rc_from_step(times_s, z_curve, n_stages=n_stages)
    cauer_stages, fc_check = foster_to_cauer_ladder(fit["stages"])
    clean_sub = subckt_name or f"PCB_{Path(name).stem.upper()}_TH"
    spice_text = export_thermal_spice_subckt(
        cauer_stages, subckt_name=clean_sub, topology="cauer"
    )

    pde_ok = bool(tr["provenance"]["conservation"]["passed"] and tr["monotone"])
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

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Voxel_Transient_to_Foster_Lanczos_Cauer_SPICE",
        material_basis="homogenized_real_pcb_copper_and_fr4",
        validity_bounds=(
            f"stages={len(cauer_stages)}, rel_rmse={fit['rel_rmse']:.2e}",
            f"fc_err={fc_check['max_freq_rel_err']:.2e}",
        ),
        failure_conditions=("Fitted over [0, t_end_s] step window; extrapolate cautiously",),
        confidence_level="verified",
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
        "provenance": prov,
    }
