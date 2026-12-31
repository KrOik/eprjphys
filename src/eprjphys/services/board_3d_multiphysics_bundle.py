"""Unified real-board 3D multiphysics bundle service (7 engines).

Runs the full verified 3D PCB analysis stack on any ``.epro2`` / ``.eprj3`` file:
1. Steady 3D anisotropic voxel thermal FVM (pours/holes/traces/pads/vias),
2. Transient L-stable/CN 3D voxel thermal FVM,
3. Coupled 3D electro-thermal voxel FVM (KCL + Joule + TCR feedback),
4. Closed-loop 3D thermal redesign advisor (ranked candidates),
5. Standard Legacy VTK 3D scalar export + round-trip verification,
6. 3-level 3D voxel thermal grid-convergence (GCI) verification,
7. Transient 3D voxel to Foster/Cauer SPICE compact RC extraction.

Returns a single structured JSON bundle + concise Markdown engineering summary.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eprjphys.services.board_thermal_redesign_advisor import run_board_thermal_redesign_advisor
from eprjphys.services.board_voxel_3d_compact_rc import extract_board_voxel_3d_compact_rc
from eprjphys.services.board_voxel_3d_electrothermal import solve_board_voxel_3d_electrothermal
from eprjphys.services.board_voxel_3d_grid_convergence import run_board_voxel_3d_grid_convergence
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient
from eprjphys.services.board_voxel_3d_vtk_export import export_board_voxel_3d_vtk


def run_board_3d_multiphysics_bundle(
    board_path: str | Path,
    *,
    nx: int = 12,
    ny: int = 12,
    power_w: float = 3.0,
    current_a: float = 2.0,
) -> dict[str, Any]:
    """Execute all seven real-board 3D multiphysics engines and aggregate audit status."""
    path_str = str(board_path)
    name = Path(path_str).name
    nx_sub = min(nx, 10)
    ny_sub = min(ny, 10)

    steady = solve_board_voxel_3d_thermal(path_str, nx=nx, ny=ny, power_w=power_w)
    trans = solve_board_voxel_3d_transient(
        path_str, nx=nx_sub, ny=ny_sub, power_w=power_w, n_steps=5
    )
    et = solve_board_voxel_3d_electrothermal(
        path_str, nx=nx_sub, ny=ny_sub, current_a=current_a
    )
    redesign = run_board_thermal_redesign_advisor(path_str, nx=nx, ny=ny, power_w=power_w)
    vtk = export_board_voxel_3d_vtk(path_str, nx=nx, ny=ny, power_w=power_w)
    gci = run_board_voxel_3d_grid_convergence(
        path_str, grids=((8, 8), (12, 12), (14, 14)), power_w=power_w
    )
    rc = extract_board_voxel_3d_compact_rc(
        path_str, nx=nx_sub, ny=ny_sub, power_w=power_w, n_steps=8, n_stages=3
    )

    st_ok = bool(steady["provenance"]["conservation"]["passed"])
    tr_ok = bool(trans["provenance"]["conservation"]["passed"] and trans["monotone"])
    et_ok = bool(et["provenance"]["conservation"]["passed"])
    rd_ok = bool(redesign["all_conservation_passed"])
    vk_ok = bool(vtk["provenance"]["conservation"]["passed"])
    gci_ok = bool(gci["all_conservation_passed"])
    rc_ok = bool(rc["all_passed"])
    all_passed = all((st_ok, tr_ok, et_ok, rd_ok, vk_ok, gci_ok, rc_ok))

    def _tag(ok: bool) -> str:
        return "**PASS**" if ok else "**FAIL**"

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
                f"`GCI={gci['gci_fine_pct']:.2f}%` | "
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
        "steady": steady,
        "transient": trans,
        "electrothermal": et,
        "redesign": redesign,
        "vtk_summary": {k: v for k, v in vtk.items() if k != "vtk_text"},
        "gci": gci,
        "compact_rc_summary": {k: v for k, v in rc.items() if k != "spice_subckt"},
        "markdown": md,
    }
