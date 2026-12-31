"""Comprehensive real-board multi-physics signoff report generator (service layer).

Loads a real ``.epro2`` / ``.eprj3`` / ``.kicad_pcb`` PCB project (or in-memory
``BoardGeometry``) and aggregates:
- ``board_multiphysics_closed_loop`` (stackup homogenization, impedance tuning,
  PDN cavity eigenmodes, via electrothermal fix),
- ``board_power_tree_electrothermal_audit`` (power-tree losses & 3D nonlinear
  radiation/convection thermal equilibrium),
- ``piezo_mlcc_plate_vibration_fem`` (board-sized & stackup-derived thickness
  Kirchhoff modal frequencies & audible-band resonance count),
- ``pcb_warpage_3d_plate_fem`` (CLT thermal bow screening derived from
  ``board.stackup`` when available).

Outputs structured JSON plus an structured engineering Markdown summary with
``board_sha256``, ``requested_params``, and ``applied_params`` provenance.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from eprjphys.services.board_voxel_3d_case import resolve_board_input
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


def _derive_plies_from_stackup(board: Any) -> tuple[tuple[PlyLayer, ...], float, str]:
    stackup = list(getattr(board, "stackup", None) or [])
    ordered = sorted(stackup, key=lambda ly: int(getattr(ly, "index", 0) or 0))
    plies: list[PlyLayer] = []
    for ly in ordered:
        kind = str(getattr(ly, "kind", "") or "").strip().lower()
        t_m = float(getattr(ly, "thickness_m", 0.0) or 0.0)
        if t_m <= 0.0:
            continue
        t_mm = t_m * 1e3
        if kind == "copper":
            cov = float(getattr(ly, "coverage", 1.0) or 1.0)
            cov = min(max(cov, 0.1), 1.0)
            # Effective homogenized modulus/CTE weighted by copper coverage vs resin fill
            e_gpa = cov * 110.0 + (1.0 - cov) * 22.0
            nu = cov * 0.34 + (1.0 - cov) * 0.14
            cte = cov * 17.0 + (1.0 - cov) * 14.0
            plies.append(PlyLayer(t_mm, e_gpa, nu, cte))
        elif kind == "dielectric":
            plies.append(PlyLayer(t_mm, 22.0, 0.14, 14.0))
    if plies:
        total_mm = max(sum(p.thickness_mm for p in plies), 0.1)
        return tuple(plies), total_mm, "board_stackup"
    fallback = (
        PlyLayer(0.035, 110.0, 0.34, 17.0),
        PlyLayer(1.53, 22.0, 0.14, 14.0),
        PlyLayer(0.018, 110.0, 0.34, 17.0),
    )
    return fallback, sum(p.thickness_mm for p in fallback), "fallback_nominal"


def generate_board_full_signoff_report(
    board_path: str | Path | Any,
    *,
    board_sha256: str | None = None,
    board_filename: str | None = None,
    board_index: int = 0,
    nx_modal: int = 48,
    ny_modal: int = 32,
    delta_t_warpage_k: float = 120.0,
) -> dict[str, Any]:
    """Run multi-physics signoff checks on a real board and render Markdown/JSON."""
    from eprjphys.solvers.board_multiphysics_closed_loop import (
        run_board_multiphysics_closed_loop,
    )
    from eprjphys.solvers.board_power_tree_electrothermal_audit import (
        run_board_power_tree_audit,
    )

    requested_params = {
        "board_index": int(board_index),
        "nx_modal": int(nx_modal),
        "ny_modal": int(ny_modal),
        "delta_t_warpage_k": float(delta_t_warpage_k),
    }

    board, board_meta = resolve_board_input(
        board_path,
        board_sha256=board_sha256,
        board_filename=board_filename,
        board_index=board_index,
    )
    lx_mm, ly_mm = _board_bbox_mm(board)
    plies, total_thickness_mm, stackup_source = _derive_plies_from_stackup(board)

    cl_res = run_board_multiphysics_closed_loop(board)
    pt_res = run_board_power_tree_audit(board)
    vib_res = solve_pcb_plate_vibration_modes(
        PcbVibrationModalSpec(
            length_a_mm=lx_mm,
            width_b_mm=ly_mm,
            thickness_mm=total_thickness_mm,
            nx=int(nx_modal),
            ny=int(ny_modal),
        )
    )
    warp_res = solve_pcb_warpage_clt(
        PcbWarpageCltSpec(
            board_x_mm=lx_mm,
            board_y_mm=ly_mm,
            delta_t_k=float(delta_t_warpage_k),
            plies=plies,
        )
    )

    all_ok = bool(
        cl_res.get("all_conservation_passed", False)
        and pt_res.get("all_conservation_passed", False)
        and vib_res["provenance"]["conservation"]["passed"]
        and warp_res["provenance"]["conservation"]["passed"]
    )
    name = board_meta["filename"]
    cl_ok = "PASS" if cl_res.get("all_conservation_passed") else "FAIL"
    pt_ok = "PASS" if pt_res.get("all_conservation_passed") else "FAIL"
    cl_conf = "verified" if cl_ok == "PASS" else "unverified"
    pt_conf = "verified" if pt_ok == "PASS" else "unverified"
    vib_ok = "PASS" if vib_res["provenance"]["conservation"]["passed"] else "FAIL"
    warp_ok = "PASS" if warp_res["provenance"]["conservation"]["passed"] else "FAIL"
    md_lines = [
        f"# 实板多物理场联合评估报告 — `{name}`",
        "",
        f"- 板廓尺寸（近似外接矩形）：`{lx_mm:.1f} × {ly_mm:.1f} mm`，叠层总厚：`{total_thickness_mm:.3f} mm`（来源：`{stackup_source}`）",
        f"- 守恒与解析核验总状态：`{'PASS' if all_ok else 'CHECK'}`",
        "",
        "| 子域引擎 | 关键指标 | 可信度 | 状态 |",
        "| --- | --- | --- | --- |",
        (
            f"| 闭环叠层/阻抗/腔体/过孔 | "
            f"`all_conservation={cl_res.get('all_conservation_passed')}` "
            f"| `{cl_conf}` | `{cl_ok}` |"
        ),
        (
            f"| 电源树 + 三维非线性热场 | `E_err={pt_res.get('board_energy_err_rel', 0.0):.2e}` "
            f"| `{pt_conf}` | `{pt_ok}` |"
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

    applied_params = {
        "board_index": int(board_meta["board_index"]),
        "nx_modal": int(nx_modal),
        "ny_modal": int(ny_modal),
        "delta_t_warpage_k": float(delta_t_warpage_k),
        "thickness_mm": round(total_thickness_mm, 6),
        "ply_count": len(plies),
        "stackup_source": stackup_source,
    }

    report = {
        "board": name,
        "board_sha256": board_meta["file_sha256"],
        "board_index": board_meta["board_index"],
        "bbox_mm": [round(lx_mm, 2), round(ly_mm, 2)],
        "thickness_mm": round(total_thickness_mm, 4),
        "stackup_source": stackup_source,
        "all_conservation_passed": all_ok,
        "requested_params": requested_params,
        "applied_params": applied_params,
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
