"""Automated end-to-end regression harness over public PCB & STEP fixtures.

Discovers public ``.epro2``, ``.eprj3``, ``.kicad_pcb``, and ``.step`` files under
``tests/fixtures/public/`` and runs:
- ``generate_board_full_signoff_report`` and 3D voxel steady/transient/electrothermal
  solvers on each real PCB fixture,
- ``run_step_transient_contact_from_file`` and ``run_step_multibody_thermal_from_file``
  on each STEP fixture.

Per-fixture exceptions are caught and recorded as ``passed=False`` so partial
failures never crash the harness or falsely report ``all_passed=True``. Empty
fixture directories also return ``all_passed=False``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eprjphys.services.board_full_signoff_report import (
    generate_board_full_signoff_report,
)
from eprjphys.services.board_voxel_3d_case import _compute_path_sha256
from eprjphys.services.board_voxel_3d_electrothermal import (
    solve_board_voxel_3d_electrothermal,
)
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal
from eprjphys.services.board_voxel_3d_transient import solve_board_voxel_3d_transient
from eprjphys.services.step_contact import (
    run_step_multibody_thermal_from_file,
    run_step_transient_contact_from_file,
)


def run_public_fixture_regression_harness(
    fixtures_dir: str | Path = "tests/fixtures/public",
    *,
    nx_steady: int = 12,
    ny_steady: int = 12,
    nx_transient: int = 10,
    ny_transient: int = 10,
    n_steps: int = 4,
    current_a: float = 2.0,
) -> dict[str, Any]:
    """Run real-board signoff and STEP contact pipelines on all public fixtures."""
    root = Path(fixtures_dir)
    if not root.exists():
        raise FileNotFoundError(f"Fixtures directory not found: {root}")

    requested_params = {
        "fixtures_dir": str(root),
        "nx_steady": int(nx_steady),
        "ny_steady": int(ny_steady),
        "nx_transient": int(nx_transient),
        "ny_transient": int(ny_transient),
        "n_steps": int(n_steps),
        "current_a": float(current_a),
    }

    board_files = sorted(
        list(root.rglob("*.epro2"))
        + list(root.rglob("*.eprj3"))
        + list(root.rglob("*.kicad_pcb"))
    )
    step_files = sorted(root.rglob("*.step"))

    entries: list[dict[str, Any]] = []
    for bf in board_files:
        try:
            board_sha256 = _compute_path_sha256(bf)
            rep = generate_board_full_signoff_report(
                str(bf),
                board_sha256=board_sha256,
            )
            vx = solve_board_voxel_3d_thermal(
                str(bf),
                nx=int(nx_steady),
                ny=int(ny_steady),
                board_sha256=board_sha256,
            )
            vt = solve_board_voxel_3d_transient(
                str(bf),
                nx=int(nx_transient),
                ny=int(ny_transient),
                n_steps=int(n_steps),
                board_sha256=board_sha256,
            )
            et = solve_board_voxel_3d_electrothermal(
                str(bf),
                nx=int(nx_transient),
                ny=int(ny_transient),
                current_a=float(current_a),
                board_sha256=board_sha256,
            )
            ok = bool(
                rep.get("all_conservation_passed")
                and vx.get("converged")
                and vx["provenance"]["conservation"]["passed"]
                and vt.get("converged")
                and vt["provenance"]["conservation"]["passed"]
                and vt.get("monotone")
                and et.get("converged")
                and et["provenance"]["conservation"]["passed"]
            )
            entries.append(
                {
                    "kind": "board",
                    "file": bf.name,
                    "board_sha256": board_sha256,
                    "passed": ok,
                    "requested_params": {
                        "nx_steady": int(nx_steady),
                        "ny_steady": int(ny_steady),
                        "nx_transient": int(nx_transient),
                        "ny_transient": int(ny_transient),
                        "n_steps": int(n_steps),
                        "current_a": float(current_a),
                    },
                    "applied_params": {
                        "nx_steady": vx["applied_params"]["nx"],
                        "ny_steady": vx["applied_params"]["ny"],
                        "nx_transient": vt["applied_params"]["nx"],
                        "ny_transient": vt["applied_params"]["ny"],
                        "n_steps": vt["applied_params"]["n_steps"],
                        "current_a": et["applied_params"]["current_a"],
                    },
                    "summary": (
                        f"bbox={rep['bbox_mm'][0]}x{rep['bbox_mm'][1]} mm, "
                        f"f1={rep['vibration']['f_num_hz'][0]:.1f} Hz, "
                        f"cu={vx['cu_voxel_fraction'] * 100:.1f}%, "
                        f"Evx={vx['energy_err_rel']:.1e}, Evt={vt['energy_err_rel']:.1e}, "
                        f"KCL={et['kcl_err_rel']:.1e}"
                    ),
                }
            )
        except Exception as exc:
            entries.append(
                {
                    "kind": "board",
                    "file": bf.name,
                    "board_sha256": None,
                    "passed": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "summary": f"error: {type(exc).__name__}",
                }
            )

    for sf in step_files:
        try:
            step_sha256 = _compute_path_sha256(sf)
            tr = run_step_transient_contact_from_file(str(sf))
            mb = run_step_multibody_thermal_from_file(str(sf))
            passed = bool(
                tr.get("all_conservation_passed")
                and mb["provenance"]["conservation"]["passed"]
                and mb.get("contact_source") == "step_brep_extracted"
            )
            entries.append(
                {
                    "kind": "step",
                    "file": sf.name,
                    "file_sha256": step_sha256,
                    "passed": passed,
                    "summary": (
                        f"faces={mb['step_face_count']}, area={mb['contact_area_mm2']:.2f} mm2, "
                        f"Tj={mb['t_junction_c']:.1f} C"
                    ),
                }
            )
        except Exception as exc:
            entries.append(
                {
                    "kind": "step",
                    "file": sf.name,
                    "file_sha256": None,
                    "passed": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "summary": f"error: {type(exc).__name__}",
                }
            )

    all_passed = bool(entries) and all(e["passed"] for e in entries)
    lines = [
        "# 公开实板与 STEP 夹具回归结果",
        "",
        "| 类型 | 文件 | 关键摘要 | 状态 |",
        "| --- | --- | --- | --- |",
    ]
    for e in entries:
        status = "PASS" if e["passed"] else "FAIL"
        lines.append(f"| `{e['kind']}` | `{e['file']}` | {e['summary']} | **{status}** |")

    return {
        "total": len(entries),
        "passed": sum(1 for e in entries if e["passed"]),
        "failed": sum(1 for e in entries if not e["passed"]),
        "category_counts": {"board": len(board_files), "step": len(step_files)},
        "all_passed": all_passed,
        "requested_params": requested_params,
        "applied_params": dict(requested_params),
        "entries": entries,
        "markdown": "\n".join(lines),
    }
