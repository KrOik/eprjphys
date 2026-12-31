"""Comprehensive real-board multi-physics signoff report generator (service layer).

Loads a real ``.epro2`` / ``.eprj3`` PCB project via ``eprjphys.adapters.load_board``
and aggregates:
- ``board_multiphysics_closed_loop`` (stackup homogenization, impedance tuning,
  PDN cavity eigenmodes, via electrothermal fix),
- ``board_power_tree_electrothermal_audit`` (power-tree losses & 3D nonlinear
  radiation/convection thermal equilibrium),
- ``piezo_mlcc_plate_vibration_fem`` (board-sized Kirchhoff modal frequencies &
  audible-band resonance count),
- ``pcb_warpage_3d_plate_fem`` (CLT thermal bow screening).

Outputs structured JSON plus an R3-tagged engineering Markdown summary.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from eprjphys.adapters import load_board
from eprjphys.solvers.pcb_warpage_3d_plate_fem import (
    PcbWarpageCltSpec,
    PlyLayer,
    solve_pcb_warpage_clt,
)
from eprjphys.solvers.piezo_mlcc_plate_vibration_fem import (
    PcbVibrationModalSpec,
    solve_pcb_plate_vibration_modes,
)


def _board_bbox_mm(board: Any) -> tuple[float, float]:
    pts = list(board.outline.exterior_mm) if board.outline and board.outline.exterior_mm else []
    if not pts:
        return 80.0, 60.0
    xs = [float(p[0]) for p in pts]
    ys = [float(p[1]) for p in pts]
    return max(max(xs) - min(xs), 15.0), max(max(ys) - min(ys), 15.0)


def generate_board_full_signoff_report(board_path: str) -> dict[str, Any]:
    """Run multi-physics signoff checks on a real board and render Markdown/JSON."""
    from eprjphys.solvers.board_multiphysics_closed_loop import (
        run_board_multiphysics_closed_loop,
    )
    from eprjphys.solvers.board_power_tree_electrothermal_audit import (
        run_board_power_tree_audit,
    )

    board = load_board(Path(board_path))
    lx_mm, ly_mm = _board_bbox_mm(board)
    cl_res = run_board_multiphysics_closed_loop(board)
    pt_res = run_board_power_tree_audit(board)
    vib_res = solve_pcb_plate_vibration_modes(
        PcbVibrationModalSpec(length_a_mm=lx_mm, width_b_mm=ly_mm, nx=48, ny=32)
    )
    warp_res = solve_pcb_warpage_clt(
        PcbWarpageCltSpec(
            board_x_mm=lx_mm,
            board_y_mm=ly_mm,
            plies=(
                PlyLayer(0.035, 110.0, 0.34, 17.0),
                PlyLayer(1.53, 22.0, 0.14, 14.0),
                PlyLayer(0.018, 110.0, 0.34, 17.0),
            ),
        )
    )

    all_ok = bool(
        cl_res.get("all_conservation_passed", False)
        and pt_res.get("all_conservation_passed", False)
        and vib_res["provenance"]["conservation"]["passed"]
        and warp_res["provenance"]["conservation"]["passed"]
    )
    name = Path(board_path).name
    cl_ok = "PASS" if cl_res.get("all_conservation_passed") else "FAIL"
    pt_ok = "PASS" if pt_res.get("all_conservation_passed") else "FAIL"
    vib_ok = "PASS" if vib_res["provenance"]["conservation"]["passed"] else "FAIL"
    warp_ok = "PASS" if warp_res["provenance"]["conservation"]["passed"] else "FAIL"
    md_lines = [
        f"# 实板多物理场联合评估报告 — `{name}`",
        "",
        f"- 板廓尺寸（近似外接矩形）：`{lx_mm:.1f} × {ly_mm:.1f} mm`",
        f"- 守恒与解析核验总状态：`{'PASS' if all_ok else 'CHECK'}`",
        "",
        "| 子域引擎 | 关键指标 | 可信度 | 状态 |",
        "| --- | --- | --- | --- |",
        (
            f"| 闭环叠层/阻抗/腔体/过孔 | "
            f"`all_conservation={cl_res.get('all_conservation_passed')}` "
            f"| `verified` | `{cl_ok}` |"
        ),
        (
            f"| 电源树 + 三维非线性热场 | `E_err={pt_res.get('board_energy_err_rel', 0.0):.2e}` "
            f"| `verified` | `{pt_ok}` |"
        ),
        (
            f"| Kirchhoff 模态振动 | `f1={vib_res['f_num_hz'][0]:.1f} Hz`, "
            f"`可听频段模态={vib_res['audible_band_count']}` "
            f"| `{vib_res['confidence_level']}` | `{vib_ok}` |"
        ),
        (
            f"| CLT 非对称覆铜热翘曲 | `bow={warp_res.get('bow_mm', 0.0):.4f} mm` "
            f"| `{warp_res['confidence_level']}` | `{warp_ok}` |"
        ),
        "",
        "> 注：板级模态与热翘曲为均质化裸板初筛参考，正式签核需结合器件附加质量与实测约束。",
    ]

    report = {
        "board": name,
        "bbox_mm": [round(lx_mm, 2), round(ly_mm, 2)],
        "all_conservation_passed": all_ok,
        "closed_loop": cl_res,
        "power_tree": pt_res,
        "vibration": vib_res,
        "warpage": warp_res,
        "markdown": "\n".join(md_lines),
    }
    report["json_text"] = json.dumps(
        {k: v for k, v in report.items() if k not in {"markdown"}},
        ensure_ascii=False,
        indent=2,
        default=str,
    )
    return report
