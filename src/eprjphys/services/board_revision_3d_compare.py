"""Real-board 3D multiphysics revision comparison service.

Compares two PCB revision files (``.epro2`` / ``.eprj3`` / ``.kicad_pcb``)
under identical 3D voxel mesh, power, port, boundary, and material conditions
across steady thermal, transient thermal, and coupled electro-thermal FVM
engines with zero silent parameter clamping.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys.services.board_voxel_3d_electrothermal import solve_board_voxel_3d_electrothermal
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient


def compare_board_revisions_3d(
    board_a: str | Path | Any,
    board_b: str | Path | Any,
    *,
    nx: int = 12,
    ny: int = 12,
    power_w: float = 3.0,
    current_a: float = 2.0,
    t_end_s: float = 12.0,
    n_steps: int = 12,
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
    ports_a: Sequence[Mapping[str, Any]] | None = None,
    ports_b: Sequence[Mapping[str, Any]] | None = None,
    allow_auto_ports: bool = True,
    waveform: str = "step",
    time_scheme: str = "backward_euler",
    memory_budget_mb: float = 2048.0,
    low_precision_opt_in: bool = False,
) -> dict[str, Any]:
    """Run identical 3D voxel thermal/transient/electro-thermal solves on two boards."""
    requested_params = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "current_a": current_a,
        "t_end_s": t_end_s,
        "n_steps": n_steps,
        "h_conv_w_m2k": h_conv_w_m2k,
        "t_amb_c": t_amb_c,
        "waveform": waveform,
        "time_scheme": time_scheme,
        "allow_auto_ports": bool(allow_auto_ports),
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": bool(low_precision_opt_in),
    }

    steady_kw: dict[str, Any] = {
        "nx": nx,
        "ny": ny,
        "power_w": power_w,
        "h_conv_w_m2k": h_conv_w_m2k,
        "h_top_w_m2k": h_top_w_m2k,
        "h_bot_w_m2k": h_bot_w_m2k,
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
    }
    trans_kw: dict[str, Any] = {
        **steady_kw,
        "t_end_s": t_end_s,
        "n_steps": n_steps,
        "t_init_c": t_init_c,
        "rho_cp_cu": rho_cp_cu,
        "rho_cp_fr4": rho_cp_fr4,
        "waveform": waveform,
        "time_scheme": time_scheme,
    }
    et_kw: dict[str, Any] = {
        "nx": nx,
        "ny": ny,
        "current_a": current_a,
        "h_conv_w_m2k": h_conv_w_m2k,
        "h_top_w_m2k": h_top_w_m2k,
        "h_bot_w_m2k": h_bot_w_m2k,
        "t_amb_c": t_amb_c,
        "t_ref_c": t_ref_c,
        "tcr_cu_per_k": tcr_cu_per_k,
        "k_cu": k_cu,
        "k_fr4_xy": k_fr4_xy,
        "k_fr4_z": k_fr4_z,
        "sigma_cu_s_m": sigma_cu_s_m,
        "sigma_fr4_s_m": sigma_fr4_s_m,
        "copper_thickness_scale": copper_thickness_scale,
        "component_powers_w": component_powers_w,
        "heat_sources": heat_sources,
        "allow_auto_ports": allow_auto_ports,
        "memory_budget_mb": memory_budget_mb,
        "low_precision_opt_in": low_precision_opt_in,
    }

    steady_a = solve_board_voxel_3d_thermal(board_a, **steady_kw)
    steady_b = solve_board_voxel_3d_thermal(board_b, **steady_kw)

    trans_a = solve_board_voxel_3d_transient(board_a, **trans_kw)
    trans_b = solve_board_voxel_3d_transient(board_b, **trans_kw)

    et_a = solve_board_voxel_3d_electrothermal(board_a, ports=ports_a, **et_kw)
    et_b = solve_board_voxel_3d_electrothermal(board_b, ports=ports_b, **et_kw)

    name_a = steady_a["board"]
    name_b = steady_b["board"]

    checks = {
        "steady_a": bool(steady_a["provenance"]["conservation"]["passed"] and steady_a["converged"]),
        "steady_b": bool(steady_b["provenance"]["conservation"]["passed"] and steady_b["converged"]),
        "transient_a": bool(trans_a["provenance"]["conservation"]["passed"] and trans_a["converged"]),
        "transient_b": bool(trans_b["provenance"]["conservation"]["passed"] and trans_b["converged"]),
        "et_a": bool(et_a["provenance"]["conservation"]["passed"] and et_a["converged"]),
        "et_b": bool(et_b["provenance"]["conservation"]["passed"] and et_b["converged"]),
    }
    all_passed = all(checks.values())

    deltas = {
        "delta_t_max_k": float(steady_b["t_max_voxel_c"] - steady_a["t_max_voxel_c"]),
        "delta_t_end_max_k": float(trans_b["t_end_max_c"] - trans_a["t_end_max_c"]),
        "delta_et_t_max_k": float(et_b["t_max_c"] - et_a["t_max_c"]),
        "delta_r_hot_mohm": float((et_b["r_hot_ohm"] - et_a["r_hot_ohm"]) * 1e3),
        "delta_cu_fraction_pct": float(
            (steady_b["cu_voxel_fraction"] - steady_a["cu_voxel_fraction"]) * 100.0
        ),
    }

    applied_params = {
        "nx": steady_a["applied_params"]["nx"],
        "ny": steady_a["applied_params"]["ny"],
        "n_steps": trans_a["applied_params"]["n_steps"],
        "total_power_w": steady_a["total_power_w"],
        "current_a": et_a["current_a"],
    }

    def _tag(ok: bool) -> str:
        return "**PASS**" if ok else "**FAIL**"

    md = "\n".join(
        [
            f"# 实板三维多物理场版本对比：`{name_a}` → `{name_b}`",
            "",
            f"统一网格：`{applied_params['nx']}×{applied_params['ny']}`（瞬态 `{applied_params['n_steps']}` 步），"
            f"热功耗 `{applied_params['total_power_w']:.2f} W`，电热激励 `{applied_params['current_a']:.2f} A`。",
            "",
            "| 指标 | 基准版 (`A`) | 改版 (`B`) | 差值 (`B - A`) | 状态 |",
            "| --- | --- | --- | --- | --- |",
            (
                f"| 覆铜体素占比 | `{steady_a['cu_voxel_fraction']*100:.2f}%` | "
                f"`{steady_b['cu_voxel_fraction']*100:.2f}%` | "
                f"`{deltas['delta_cu_fraction_pct']:+.2f} pp` | "
                f"{_tag(checks['steady_a'] and checks['steady_b'])} |"
            ),
            (
                f"| 稳态最高温 | `{steady_a['t_max_voxel_c']:.2f} C` | "
                f"`{steady_b['t_max_voxel_c']:.2f} C` | "
                f"`{deltas['delta_t_max_k']:+.2f} K` | "
                f"{_tag(checks['steady_a'] and checks['steady_b'])} |"
            ),
            (
                f"| 瞬态末态最高温 | `{trans_a['t_end_max_c']:.2f} C` | "
                f"`{trans_b['t_end_max_c']:.2f} C` | "
                f"`{deltas['delta_t_end_max_k']:+.2f} K` | "
                f"{_tag(checks['transient_a'] and checks['transient_b'])} |"
            ),
            (
                f"| 电热耦合最高温 | `{et_a['t_max_c']:.2f} C` | "
                f"`{et_b['t_max_c']:.2f} C` | "
                f"`{deltas['delta_et_t_max_k']:+.2f} K` | "
                f"{_tag(checks['et_a'] and checks['et_b'])} |"
            ),
            (
                f"| 热态等效电阻 | `{et_a['r_hot_ohm']*1e3:.3f} mOhm` | "
                f"`{et_b['r_hot_ohm']*1e3:.3f} mOhm` | "
                f"`{deltas['delta_r_hot_mohm']:+.3f} mOhm` | "
                f"{_tag(checks['et_a'] and checks['et_b'])} |"
            ),
            "",
            f"总核验状态：{_tag(all_passed)}（仅供工程版本对比初筛，未计入整机风道与器件手册热阻）。",
        ]
    )

    return {
        "board_a": name_a,
        "board_b": name_b,
        "all_conservation_passed": all_passed,
        "checks": checks,
        "deltas": deltas,
        "requested_params": requested_params,
        "applied_params": applied_params,
        "steady_a": steady_a,
        "steady_b": steady_b,
        "transient_a": trans_a,
        "transient_b": trans_b,
        "electrothermal_a": et_a,
        "electrothermal_b": et_b,
        "markdown": md,
    }
