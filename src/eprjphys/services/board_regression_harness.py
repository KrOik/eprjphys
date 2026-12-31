"""Automated end-to-end regression harness over public PCB & STEP fixtures.

Discovers public ``.epro2``, ``.eprj3``, and ``.step`` files under
``tests/fixtures/public/`` and runs:
- ``generate_board_full_signoff_report`` on each real PCB fixture,
- ``run_step_transient_contact_from_file`` and ``run_step_multibody_thermal_from_file``
  on each STEP fixture.

Returns structured JSON telemetry plus a concise Markdown summary table.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from eprjphys.services.board_full_signoff_report import (
    generate_board_full_signoff_report,
)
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
) -> dict[str, Any]:
    """Run real-board signoff and STEP contact pipelines on all public fixtures."""
    root = Path(fixtures_dir)
    if not root.exists():
        raise FileNotFoundError(f"Fixtures directory not found: {root}")

    board_files = sorted(
        list(root.rglob("*.epro2")) + list(root.rglob("*.eprj3"))
    )
    step_files = sorted(root.rglob("*.step"))

    entries: list[dict[str, Any]] = []
    for bf in board_files:
        rep = generate_board_full_signoff_report(str(bf))
        vx = solve_board_voxel_3d_thermal(str(bf), nx=12, ny=12)
        vt = solve_board_voxel_3d_transient(str(bf), nx=10, ny=10, n_steps=4)
        et = solve_board_voxel_3d_electrothermal(str(bf), nx=10, ny=10, current_a=2.0)
        ok = bool(
            rep["all_conservation_passed"]
            and vx["provenance"]["conservation"]["passed"]
            and vt["provenance"]["conservation"]["passed"]
            and vt["monotone"]
            and et["provenance"]["conservation"]["passed"]
        )
        entries.append(
            {
                "kind": "board",
                "file": bf.name,
                "passed": ok,
                "summary": (
                    f"bbox={rep['bbox_mm'][0]}x{rep['bbox_mm'][1]} mm, "
                    f"f1={rep['vibration']['f_num_hz'][0]:.1f} Hz, "
                    f"cu={vx['cu_voxel_fraction'] * 100:.1f}%, "
                    f"Evx={vx['energy_err_rel']:.1e}, Evt={vt['energy_err_rel']:.1e}, "
                    f"KCL={et['kcl_err_rel']:.1e}"
                ),
            }
        )

    for sf in step_files:
        tr = run_step_transient_contact_from_file(str(sf))
        mb = run_step_multibody_thermal_from_file(str(sf))
        passed = bool(
            tr["all_conservation_passed"]
            and mb["provenance"]["conservation"]["passed"]
            and mb["contact_source"] == "step_brep_extracted"
        )
        entries.append(
            {
                "kind": "step",
                "file": sf.name,
                "passed": passed,
                "summary": (
                    f"faces={mb['step_face_count']}, area={mb['contact_area_mm2']:.2f} mm2, "
                    f"Tj={mb['t_junction_c']:.1f} C"
                ),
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
        "all_passed": all_passed,
        "entries": entries,
        "markdown": "\n".join(lines),
    }
