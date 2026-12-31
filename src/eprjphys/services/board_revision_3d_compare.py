"""Real-board 3D multiphysics revision comparison service.

Compares two PCB revision files (``.epro2`` / ``.eprj3``) under identical 3D
voxel mesh, power, and current conditions across steady thermal, transient
thermal, and coupled electro-thermal FVM engines.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eprjphys.services.board_voxel_3d_electrothermal import solve_board_voxel_3d_electrothermal
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient


def compare_board_revisions_3d(
    board_a: str | Path,
    board_b: str | Path,
    *,
    nx: int = 12,
    ny: int = 12,
    power_w: float = 3.0,
    current_a: float = 2.0,
) -> dict[str, Any]:
    """Run identical 3D voxel thermal/transient/electro-thermal solves on two boards."""
    path_a = str(board_a)
    path_b = str(board_b)
    name_a = Path(path_a).name
    name_b = Path(path_b).name

    nx_sub = min(nx, 10)
    ny_sub = min(ny, 10)

    steady_a = solve_board_voxel_3d_thermal(path_a, nx=nx, ny=ny, power_w=power_w)
    steady_b = solve_board_voxel_3d_thermal(path_b, nx=nx, ny=ny, power_w=power_w)

    trans_a = solve_board_voxel_3d_transient(
        path_a, nx=nx_sub, ny=ny_sub, power_w=power_w, n_steps=5
    )
    trans_b = solve_board_voxel_3d_transient(
        path_b, nx=nx_sub, ny=ny_sub, power_w=power_w, n_steps=5
    )

    et_a = solve_board_voxel_3d_electrothermal(
        path_a, nx=nx_sub, ny=ny_sub, current_a=current_a
    )
    et_b = solve_board_voxel_3d_electrothermal(
        path_b, nx=nx_sub, ny=ny_sub, current_a=current_a
    )

    checks = {
        "steady_a": bool(steady_a["provenance"]["conservation"]["passed"]),
        "steady_b": bool(steady_b["provenance"]["conservation"]["passed"]),
        "transient_a": bool(
            trans_a["provenance"]["conservation"]["passed"] and trans_a["monotone"]
        ),
        "transient_b": bool(
            trans_b["provenance"]["conservation"]["passed"] and trans_b["monotone"]
        ),
        "et_a": bool(et_a["provenance"]["conservation"]["passed"]),
        "et_b": bool(et_b["provenance"]["conservation"]["passed"]),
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

    def _tag(ok: bool) -> str:
        return "**PASS**" if ok else "**FAIL**"

    md = "\n".join(
        [
            f"# 实板三维多物理场版本对比：`{name_a}` → `{name_b}`",
            "",
            f"统一网格：`{nx}×{ny}`（瞬态/电热 `{nx_sub}×{ny_sub}`），"
            f"热功耗 `{power_w:.2f} W`，电热激励 `{current_a:.2f} A`。",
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
        "steady_a": steady_a,
        "steady_b": steady_b,
        "transient_a": trans_a,
        "transient_b": trans_b,
        "electrothermal_a": et_a,
        "electrothermal_b": et_b,
        "markdown": md,
    }
